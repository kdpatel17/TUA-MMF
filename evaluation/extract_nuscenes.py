"""Measure ego motion from raw nuScenes camera, LiDAR and radar files. One .npz per scene.

    python -m evaluation.extract_nuscenes            (about 10 minutes for 95 scenes on 10 cores)

* radar_v : forward speed from Doppler. RANSAC over static targets, then least squares.
* cam_w   : yaw rate from optical flow in CAM_FRONT. Uses x*dv - y*du, in which the unknown
            depth of each point cancels for forward motion.
* lidar_w : yaw rate from point-to-line registration of consecutive LIDAR_TOP sweeps.

Camera and LiDAR rates belong to an interval, so they are stamped at its midpoint.
"""
import json, os, sys, time, collections
import numpy as np, cv2
from scipy.spatial import cKDTree
from concurrent.futures import ProcessPoolExecutor
cv2.setNumThreads(1)
from evaluation.data import CACHE, ROOT
R=str(ROOT).replace('\\','/')+'/'; OUT=str(CACHE/'nuscenes')
def radar_pcd(p):
    raw=open(p,'rb').read(); i=raw.index(b'DATA binary\n')+12
    n=int([l for l in raw[:i].split(b'\n') if l.startswith(b'POINTS')][0].split()[1])
    dt=np.dtype([('x','<f4'),('y','<f4'),('z','<f4'),('dyn','i1'),('id','<i2'),('rcs','<f4'),('vx','<f4'),('vy','<f4'),('vxc','<f4'),('vyc','<f4'),('q','i1'),('amb','i1'),('xr','i1'),('yr','i1'),('inv','i1'),('pdh','i1'),('vxr','i1'),('vyr','i1')])
    return np.frombuffer(raw[i:i+n*dt.itemsize],dt)
def radar_speed(files,base):
    t,v,s=[],[],[]
    for ts,f,_ in files:
        a=radar_pcd(base+f); r=np.hypot(a['x'],a['y']); ok=(r>1)&np.isfinite(a['vx'])
        a=a[ok]; r=r[ok]
        if len(a)<6: continue
        vr=(a['x']*a['vx']+a['y']*a['vy'])/r; ux=a['x']/r; uy=a['y']/r
        H=np.c_[ux,uy]; best=None; rng=np.random.default_rng(0)
        for _ in range(40):
            j=rng.choice(len(a),2,replace=False)
            try: m=np.linalg.solve(H[j],-vr[j])
            except np.linalg.LinAlgError: continue
            inl=np.abs(H@m+vr)<0.25
            if best is None or inl.sum()>best.sum(): best=inl
        if best is None or best.sum()<5: continue
        m=np.linalg.lstsq(H[best],-vr[best],rcond=None)[0]
        t.append(ts); v.append(m[0]); s.append(best.sum())
    return np.array(t),np.array(v),np.array(s)
def cam_yaw(files,base,K):
    f0=K[0][0]; prev=None; tp=None; t,w,s=[],[],[]
    for ts,f,_ in files:
        im=cv2.imread(base+f,cv2.IMREAD_REDUCED_GRAYSCALE_2)
        if im is None: continue
        im=im[60:300]      # far field, horizon band; half resolution
        if prev is not None:
            p0=cv2.goodFeaturesToTrack(prev,250,0.01,12)
            if p0 is not None and len(p0)>20:
                p1,st,_=cv2.calcOpticalFlowPyrLK(prev,im,p0,None,winSize=(21,21),maxLevel=3)
                g=st[:,0]==1; a=p0[g,0]*2; b=p1[g,0]*2; a[:,1]+=120; b[:,1]+=120
                if len(a)>15:
                    x=(a[:,0]-K[0][2])/f0; y=(a[:,1]-K[1][2])/f0; du=(b[:,0]-a[:,0])/f0; dv=(b[:,1]-a[:,1])/f0
                    # small-motion model: du = -(1+x^2) wy + xy wx + y wz + x*tz_i  -> depth-free via robust fit using the FOE (x,y)=0
                    # eliminate depth: x*dv - y*du has no forward-translation term
                    A=np.c_[x*(1+y*y)-y*x*y, -(x*x*y)+y*(1+x*x), -(x*x+y*y)]  # [wx, wy, wz]
                    c=x*dv-y*du
                    W=np.ones(len(c))
                    for _ in range(8):
                        m=np.linalg.lstsq(A*W[:,None],c*W,rcond=None)[0]; r=c-A@m; sc=1.4826*np.median(np.abs(r))+1e-7
                        W=1/np.sqrt(1+(r/(2*sc))**2)
                    dt=ts-tp; t.append((ts+tp)/2); w.append(-m[1]/dt); s.append(len(a))
        prev=im; tp=ts
    return np.array(t),np.array(w),np.array(s)
def lidar_yaw(files,base):
    prev=None; tp=None; t,w,s=[],[],[]
    for ts,f,_ in files:
        a=np.fromfile(base+f,np.float32).reshape(-1,5); r=np.hypot(a[:,0],a[:,1])
        m=(r>4)&(r<70)&(a[:,2]>-1.0)&(a[:,2]<3); p=a[m][:, :2]
        if len(p)<500: continue
        p=p[::max(1,len(p)//2500)]
        if prev is not None:
            dt=ts-tp; T=prev[1].copy(); src=p; tree=prev[0]
            for it in range(12):
                c,sn=np.cos(T[2]),np.sin(T[2]); q=src@np.array([[c,sn],[-sn,c]])+T[:2]
                d,j=tree.query(q,distance_upper_bound=1.5 if it<4 else 0.5); g=np.isfinite(d)
                if g.sum()<100: break
                A=src[g]; B=prev[2][j[g]]; n=prev[3][j[g]]; e=((B-q[g])*n).sum(1)
                R1=np.c_[-sn*A[:,0]-c*A[:,1], c*A[:,0]-sn*A[:,1]]
                J=np.c_[n,(R1*n).sum(1)]; wgt=1/(1+(e/0.1)**2)
                dx=np.linalg.lstsq(J*np.sqrt(wgt)[:,None],e*np.sqrt(wgt),rcond=None)[0]; T+=dx
                if np.abs(dx).max()<5e-5: break
            t.append((ts+tp)/2); w.append(T[2]/dt); s.append(T[0]/dt); mot=T
        else: mot=np.zeros(3)
        tr=cKDTree(p); _,k=tr.query(p,k=6); nb=p[k]; cen=nb-nb.mean(1,keepdims=True); C=np.einsum('nki,nkj->nij',cen,cen)
        ev,U=np.linalg.eigh(C); prev=(tr,mot,p,U[:,:,0]); tp=ts
    return np.array(t),np.array(w),np.array(s)
def job(a):
    ds,sc,idx,cal=a; base=R+ds+'/'; o=f'{OUT}/{ds}__{sc}.npz'
    if os.path.exists(o): return sc,0
    t0=time.time(); d={}
    cb=lambda k: json.load(open(base+f'can_bus/{sc}_{k}.json'))
    z=cb('zoe_veh_info'); d['wheel_t']=np.array([x['utime'] for x in z])*1e-6; d['wheel_v']=np.array([[x['FL_wheel_speed'],x['FR_wheel_speed'],x['RL_wheel_speed'],x['RR_wheel_speed']] for x in z]).mean(1)*2*np.pi*0.305/60
    m=cb('ms_imu'); d['imu_t']=np.array([x['utime'] for x in m])*1e-6; d['imu_w']=np.array([x['rotation_rate'][2] for x in m])
    p=cb('pose'); d['pose_t']=np.array([x['utime'] for x in p])*1e-6; d['pose_w']=np.array([x['rotation_rate'][2] for x in p]); d['pose_v']=np.array([x['vel'][0] for x in p])
    d['radar_t'],d['radar_v'],d['radar_n']=radar_speed(idx['RADAR_FRONT'],base)
    d['cam_t'],d['cam_w'],d['cam_n']=cam_yaw(idx['CAM_FRONT'],base,np.array(cal[idx['CAM_FRONT'][0][2]]['camera_intrinsic']))
    d['lidar_t'],d['lidar_w'],d['lidar_v']=lidar_yaw(idx['LIDAR_TOP'],base)
    np.savez(o,**d); return sc,time.time()-t0
def index(folder,version):
    """Files of the three sensors per scene, limited to those present on disk."""
    b=R+folder+'/'; meta=lambda n: json.load(open(b+version+'/'+n+'.json'))
    sc={s['token']:s['name'] for s in meta('scene')}; smp={s['token']:s['scene_token'] for s in meta('sample')}
    chans=('RADAR_FRONT','CAM_FRONT','LIDAR_TOP')
    have={f for k in ('samples','sweeps') for c in chans for f in os.listdir(b+k+'/'+c)}
    out=collections.defaultdict(lambda: collections.defaultdict(list))
    for d in meta('sample_data'):
        ch=d['filename'].split('/')[1]
        if ch in chans and os.path.basename(d['filename']) in have:
            out[sc[smp[d['sample_token']]]][ch].append((d['timestamp']*1e-6,d['filename'],d['calibrated_sensor_token']))
    return {s:{c:sorted(x) for c,x in v.items()} for s,v in out.items()}
if __name__=='__main__':
    os.makedirs(OUT,exist_ok=True)
    ix={d:index(d,v) for d,v in (('nuscenes','v1.0-mini'),('nuscenes_trainval01','v1.0-trainval'))}
    lim=int(sys.argv[1]) if len(sys.argv)>1 else None; jobs=[]
    for ds,v in [('nuscenes','v1.0-mini'),('nuscenes_trainval01','v1.0-trainval')]:
        cal={c['token']:c for c in json.load(open(R+ds+'/'+v+'/calibrated_sensor.json'))}
        for sc in sorted(ix[ds]):
            u={f[2] for ch in ix[ds][sc].values() for f in ch}; jobs.append((ds,sc,ix[ds][sc],{k:cal[k] for k in u}))
    jobs=jobs[:lim]; n=10
    with ProcessPoolExecutor(n) as ex:
        for sc,dt in ex.map(job,jobs): print(sc,round(dt,1),flush=True)
