"""Regression tests for ordered dashboard WebSocket event fan-out."""
import asyncio

from dashboard.server import DashboardServer


class _Client:
    closed_with = None

    async def close(self, code=1000, reason=""):
        self.closed_with = code


def _server_with_client(queue_size=100):
    server = object.__new__(DashboardServer)
    client = _Client()
    server._clients = {client}
    server._history = []
    server._client_queues = {client: asyncio.Queue(maxsize=queue_size)}
    server._client_tasks = {}
    server._event_sequence = 0
    return server, client


def test_broadcast_assigns_monotonic_sequence_and_preserves_fifo_order():
    server, client = _server_with_client()
    original = {"type": "status", "state": "listening"}

    async def exercise():
        await server.broadcast(original)
        await server.broadcast({"type": "status", "state": "speaking"})

    asyncio.run(exercise())

    queue = server._client_queues[client]
    first = queue.get_nowait()
    second = queue.get_nowait()
    assert [first["seq"], second["seq"]] == [1, 2]
    assert [first["state"], second["state"]] == ["listening", "speaking"]
    assert "seq" not in original
    assert server._history == [first, second]


def test_broadcast_drops_a_client_whose_outbound_queue_is_full():
    server, client = _server_with_client(queue_size=1)
    pending = {"type": "status", "state": "old"}
    server._client_queues[client].put_nowait(pending)

    async def exercise():
        await server.broadcast({"type": "status", "state": "new"})
        await asyncio.sleep(0)  # deixa o close agendado rodar

    asyncio.run(exercise())
    assert client.closed_with == 1013

    assert client not in server._clients
    assert client not in server._client_queues
    assert server._history[-1]["state"] == "new"


def test_history_remains_bounded_while_sequence_keeps_increasing():
    server, client = _server_with_client(queue_size=400)

    async def exercise():
        for index in range(305):
            await server.broadcast({"type": "log", "text": str(index)})

    asyncio.run(exercise())

    assert len(server._history) == 300
    assert server._history[0]["seq"] == 6
    assert server._history[-1]["seq"] == 305
