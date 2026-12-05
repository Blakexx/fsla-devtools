"""THE STOPWATCHES a timing entry's executor times its call with (docs/specs/measurement/timing.md#stopwatches): each turns the
entry's zero-argument call into the timed callable a `Timed` holds (one call, its time in milliseconds) and names its
instrument, which the session records. The session, its interleaving, rounds and store are the same whichever stopwatch an
entry uses.

- `events(call)`, instrument `cuda_events`: two CUDA events around one call on the current stream. The span is the stream's:
  where the host issues the call slower than the device runs it, the device waits inside the span and the time holds that
  wait -- the call as a caller pays it.
- `graph_replay(call)`, instrument `cuda_graph_replay`: the call captured once into a CUDA graph (after `WARM_CALLS` eager
  calls on a side stream, as capture needs), and each timed call two events around one replay. The host's work of the call
  is done once at capture, so the time is the device's: the launches the call makes, at the addresses the capture saw. A
  call whose work cannot be captured (a host synchronization, an allocation outside the capture's pool, a launch the graph
  refuses) is refused at capture, named.
"""
from __future__ import annotations

from collections.abc import Callable

#: the eager calls on a side stream before the capture (the caching allocator's and the libraries' first-call work done
#: outside it)
WARM_CALLS = 3
#: each stopwatch's instrument, as the session records it
INSTRUMENTS = {"events": "cuda_events", "graph_replay": "cuda_graph_replay"}


class StopwatchError(RuntimeError):
    """A call a stopwatch cannot time, in words."""


def _span(run: Callable[[], object]) -> float:
    import torch

    start, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
    torch.cuda.synchronize()
    start.record()
    run()
    end.record()
    torch.cuda.synchronize()
    return start.elapsed_time(end)


def events(call: Callable[[], object]) -> Callable[[], float]:
    """The direct stopwatch: each timed call is `call` itself between two CUDA events."""
    return lambda: _span(call)


class _Replay:
    """A captured call's timed replay. A CUDA graph holds raw device addresses, never the tensors behind them: the replay holds
    the call too, and so everything the call holds (its inputs, its workspace), for as long as the graph can run -- freed
    behind the graph, those bytes stay valid only until the caching allocator returns them to the device, and a replay after
    that reads freed memory."""

    def __init__(self, graph, call: Callable[[], object]):
        self.graph, self.call = graph, call

    def __call__(self) -> float:
        return _span(self.graph.replay)


def graph_replay(call: Callable[[], object]) -> Callable[[], float]:
    """The replay stopwatch: `call` captured once into a CUDA graph, each timed call one replay between two CUDA events."""
    import torch

    side = torch.cuda.Stream()
    side.wait_stream(torch.cuda.current_stream())
    with torch.cuda.stream(side):
        for _ in range(WARM_CALLS):
            call()
    torch.cuda.current_stream().wait_stream(side)
    torch.cuda.synchronize()
    graph = torch.cuda.CUDAGraph()
    try:
        with torch.cuda.graph(graph):
            call()
    except RuntimeError as e:
        raise StopwatchError(f"the call cannot be captured into a CUDA graph, so it has no replay form: {e}") from e
    torch.cuda.synchronize()
    return _Replay(graph, call)


def stopwatch(form: str, call: Callable[[], object]) -> tuple[Callable[[], float], str]:
    """The timed callable of `call` under the stopwatch `form` (`events`, `graph_replay`) and its instrument's name."""
    if form not in INSTRUMENTS:
        raise StopwatchError(f"no stopwatch {form!r}: the forms are {sorted(INSTRUMENTS)}")
    return (events if form == "events" else graph_replay)(call), INSTRUMENTS[form]
