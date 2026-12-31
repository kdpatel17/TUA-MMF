"""Small stand-ins for an MQTT and a Kafka broker, so that the real client libraries can be tested without a server.

They know just enough of both protocols for one test. They say nothing about how a real broker behaves under load.
"""
from __future__ import annotations

import asyncio
import struct
import threading


class _Server:
    """An asyncio server on a free local port, in a thread of its own."""

    def __init__(self):
        self.loop, self.open, ready = asyncio.new_event_loop(), set(), threading.Event()

        def run():
            asyncio.set_event_loop(self.loop)
            self.server = self.loop.run_until_complete(asyncio.start_server(self._serve, "127.0.0.1", 0))
            self.port = self.server.sockets[0].getsockname()[1]
            ready.set()
            self.loop.run_forever()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        ready.wait()

    async def _serve(self, reader, writer):
        self.open.add(writer)
        try:
            await self.talk(reader, writer)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.open.discard(writer)
            self.gone(writer)
            writer.close()

    def gone(self, writer):
        pass

    def call(self, f, *args):
        """Run ``f`` in the thread of the server and wait for it."""
        done = threading.Event()
        self.loop.call_soon_threadsafe(lambda: (f(*args), done.set()))
        assert done.wait(5)

    def drop_all(self):
        """The network breaks: all connections end."""
        self.call(lambda: [w.transport.abort() for w in list(self.open)])

    def close(self):
        self.drop_all()
        self.call(self.server.close)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class MqttBroker(_Server):
    """MQTT 3.1.1 with QoS 0. ``kept``: retained messages, sent to every new subscriber."""

    def __init__(self, kept: dict[str, bytes] | None = None):
        self.filters, self.kept = {}, kept or {}
        super().__init__()

    async def talk(self, reader, writer):
        while True:
            head, size, shift = (await reader.readexactly(1))[0], 0, 0
            while True:
                b = (await reader.readexactly(1))[0]
                size, shift = size | (b & 127) << shift, shift + 7
                if b < 128:
                    break
            body, kind = await reader.readexactly(size), head >> 4
            if kind == 1:
                writer.write(b"\x20\x02\x00\x00")
            elif kind == 8:
                topics, at = [], 2
                while at < size:
                    n = struct.unpack_from(">H", body, at)[0]
                    topics.append(body[at + 2:at + 2 + n].decode())
                    at += 3 + n
                self.filters.setdefault(writer, []).extend(topics)
                writer.write(bytes([0x90, 2 + len(topics)]) + body[:2] + bytes(len(topics)))
                for topic, payload in self.kept.items():
                    self.send(topic, payload, writer, retained=True)
            elif kind == 3:
                n = struct.unpack_from(">H", body)[0]
                self.send(body[2:2 + n].decode(), body[2 + n:])
            elif kind == 12:
                writer.write(b"\xd0\x00")
            elif kind == 14:
                return

    def send(self, topic, payload, only=None, retained=False):
        from paho.mqtt.client import topic_matches_sub

        name = topic.encode()
        size, length = 2 + len(name) + len(payload), b""
        while True:
            size, b = size >> 7, size & 127
            length += bytes([b | 128 * (size > 0)])
            if not size:
                break
        packet = bytes([0x30 | retained]) + length + struct.pack(">H", len(name)) + name + payload
        for writer, filters in self.filters.items():
            if (only is None or writer is only) and any(topic_matches_sub(f, topic) for f in filters):
                writer.write(packet)

    def gone(self, writer):
        self.filters.pop(writer, None)


class KafkaBroker(_Server):
    """One partition per topic, in memory. The messages are built with the classes of kafka-python itself."""

    KNOWN = {18: (0, 3), 3: (1, 8), 2: (1, 5), 1: (4, 6), 0: (3, 7), 22: (0, 1)}  # ApiVersions, Metadata, ListOffsets, Fetch, Produce, InitProducerId

    def __init__(self):
        self.logs, self.news = {}, asyncio.Event()  # topic -> batches as (first offset, number of records, bytes)
        super().__init__()

    def end(self, topic):
        log = self.logs.setdefault(topic, [])
        return log[-1][0] + log[-1][1] if log else 0

    async def talk(self, reader, writer):
        from kafka.protocol import consumer, metadata, producer

        requests = {c.API_KEY: (c, getattr(m, n.replace("Request", "Response"))) for m in (consumer, metadata, producer)
                    for n in dir(m) if n.endswith("Request") for c in [getattr(m, n)]}
        while True:
            data = await reader.readexactly(struct.unpack(">i", await reader.readexactly(4))[0])
            key, version, number = struct.unpack_from(">hhi", data)
            request, response = requests[key]
            if key == 18 and version > self.KNOWN[18][1]:
                version, answer = 0, response(error_code=35, api_keys=[])
            else:
                answer = await getattr(self, "on_" + request.__name__[:-7])(request.decode(data, version=version, header=True), response)
            answer.API_VERSION = version
            answer.with_header(correlation_id=number)
            writer.write(answer.encode(header=True, framed=True))

    async def on_ApiVersions(self, _, R):
        return R(error_code=0, api_keys=[R.ApiVersion(api_key=k, min_version=a, max_version=b) for k, (a, b) in self.KNOWN.items()])

    async def on_Metadata(self, q, R):
        names = [t.name for t in q.topics or ()] or list(self.logs)
        P = R.MetadataResponseTopic.MetadataResponsePartition
        return R(brokers=[R.MetadataResponseBroker(node_id=0, host="127.0.0.1", port=self.port, rack=None)], cluster_id="test", controller_id=0, topics=[
            R.MetadataResponseTopic(error_code=0, name=n, is_internal=False, partitions=[
                P(error_code=0, partition_index=0, leader_id=0, leader_epoch=0, replica_nodes=[0], isr_nodes=[0], offline_replicas=[])]) for n in names])

    async def on_ListOffsets(self, q, R):
        T = R.ListOffsetsTopicResponse
        return R(topics=[T(name=t.name, partitions=[T.ListOffsetsPartitionResponse(
            partition_index=p.partition_index, error_code=0, timestamp=-1, offset=0 if p.timestamp == -2 else self.end(t.name), leader_epoch=0) for p in t.partitions]) for t in q.topics])

    async def on_Fetch(self, q, R):
        T, until = R.FetchableTopicResponse, self.loop.time() + q.max_wait_ms / 1000
        while True:
            found = {(t.topic, p.partition): b"".join(raw for first, n, raw in self.logs.setdefault(t.topic, []) if first + n > p.fetch_offset)
                     for t in q.topics for p in t.partitions}
            if any(found.values()) or self.loop.time() >= until:
                break
            self.news.clear()
            try:
                await asyncio.wait_for(self.news.wait(), max(until - self.loop.time(), 0.001))
            except TimeoutError:
                pass
        return R(responses=[T(topic=t.topic, partitions=[T.PartitionData(
            partition_index=p.partition, error_code=0, high_watermark=self.end(t.topic), last_stable_offset=self.end(t.topic), log_start_offset=0,
            aborted_transactions=[], records=found[t.topic, p.partition]) for p in t.partitions]) for t in q.topics])

    async def on_Produce(self, q, R):
        T, topics = R.TopicProduceResponse, []
        for t in q.topic_data:
            parts = []
            for p in t.partition_data:
                raw, first = bytearray(p.records), self.end(t.name)
                struct.pack_into(">q", raw, 0, first)  # the broker decides on the offset
                self.logs[t.name].append((first, struct.unpack_from(">i", raw, 57)[0], bytes(raw)))
                parts.append(T.PartitionProduceResponse(index=p.index, error_code=0, base_offset=first, log_append_time_ms=-1, log_start_offset=0))
            topics.append(T(name=t.name, partition_responses=parts))
        self.news.set()
        return R(responses=topics)

    async def on_InitProducerId(self, _, R):
        return R(error_code=0, producer_id=7, producer_epoch=0)
