"""THE STOPWATCHES (`fsla_devtools.timing.stopwatch`, docs/specs/measurement/timing.md#stopwatches): the direct form times the
call between two events each time; the replay form warms the call on a side stream, captures it once and times each replay;
a call the capture refuses is refused by name. `torch` is a stand-in that logs what is done, so no test needs a GPU."""
import sys
import types
import unittest
from contextlib import contextmanager


def fake_torch(log, capture_fails=False):
    cuda = types.SimpleNamespace()

    class Event:
        def __init__(self, enable_timing):
            self.t = None

        def record(self):
            log.append("record")

        def elapsed_time(self, end):
            return 0.25

    class Graph:
        def replay(self):
            log.append("replay")

    @contextmanager
    def graph(g):
        log.append("capture")
        if capture_fails:
            raise RuntimeError("operation not permitted when stream is capturing")
        yield

    @contextmanager
    def stream(s):
        log.append("side")
        yield

    class Stream:
        def wait_stream(self, other):
            pass

    cuda.Event, cuda.CUDAGraph, cuda.graph, cuda.stream, cuda.Stream = Event, Graph, graph, stream, Stream
    cuda.synchronize = lambda: None
    cuda.current_stream = lambda: Stream()
    return types.SimpleNamespace(cuda=cuda)


class Stopwatch(unittest.TestCase):
    def setUp(self):
        self.log = []
        self.saved = sys.modules.get("torch")
        self.addCleanup(lambda: sys.modules.__setitem__("torch", self.saved) if self.saved else sys.modules.pop("torch", None))

    def call(self):
        self.log.append("call")

    def test_the_direct_form_times_the_call_itself(self):
        from fsla_devtools.timing import stopwatch

        sys.modules["torch"] = fake_torch(self.log)
        timed, instrument = stopwatch.stopwatch("events", self.call)
        self.assertEqual((timed(), instrument), (0.25, "cuda_events"))
        self.assertEqual(self.log, ["record", "call", "record"])

    def test_the_replay_form_captures_once_and_times_each_replay(self):
        from fsla_devtools.timing import stopwatch

        sys.modules["torch"] = fake_torch(self.log)
        timed, instrument = stopwatch.stopwatch("graph_replay", self.call)
        self.assertEqual(self.log, ["side"] + ["call"] * stopwatch.WARM_CALLS + ["capture", "call"])
        self.log.clear()
        self.assertEqual((timed(), timed(), instrument), (0.25, 0.25, "cuda_graph_replay"))
        self.assertEqual(self.log, ["record", "replay", "record"] * 2)       # the call itself never runs again

    def test_the_replay_holds_the_call_and_so_everything_the_call_holds(self):
        # a graph holds raw device addresses: the call's own state (its tensors) must live as long as the replay can run
        import gc
        import weakref

        from fsla_devtools.timing import stopwatch

        sys.modules["torch"] = fake_torch(self.log)

        class Call:
            def __call__(self):
                pass

        call = Call()
        alive = weakref.ref(call)
        timed, _ = stopwatch.stopwatch("graph_replay", call)
        del call
        gc.collect()
        self.assertIsNotNone(alive())
        del timed
        gc.collect()
        self.assertIsNone(alive())

    def test_a_call_the_capture_refuses_and_an_unknown_form_are_refused_by_name(self):
        from fsla_devtools.timing import stopwatch

        sys.modules["torch"] = fake_torch(self.log, capture_fails=True)
        with self.assertRaisesRegex(stopwatch.StopwatchError, "cannot be captured into a CUDA graph"):
            stopwatch.stopwatch("graph_replay", self.call)
        with self.assertRaisesRegex(stopwatch.StopwatchError, "no stopwatch 'eager'"):
            stopwatch.stopwatch("eager", self.call)


if __name__ == "__main__":
    unittest.main()
