"""THE STOPWATCH (`fsla_devtools.timing.stopwatch`, docs/specs/measurement/timing.md#the-stopwatch): each timed call runs under
activity tracing between two events and gives its host time (the events) and its GPU time (the union of its kernels' device
spans); a call that launches no kernel is refused by name. `torch` is a stand-in that logs what is done, so no test needs a
GPU."""
import os
import sys
import types
import unittest
from contextlib import contextmanager
from unittest import mock


def fake_torch(log, spans):
    """A torch whose profiler's events are CUDA kernels over `spans` (microseconds) and one host event."""
    cuda = types.SimpleNamespace(synchronize=lambda: None, _sleep=lambda cycles: log.append("warm"))

    class Event:
        def __init__(self, enable_timing):
            pass

        def record(self):
            log.append("record")

        def elapsed_time(self, end):
            return 0.25

    cuda.Event = Event
    device = types.SimpleNamespace(CUDA="cuda", CPU="cpu")

    def event(kind, a, b, parent=None):
        return types.SimpleNamespace(name=kind, device_type=kind, time_range=types.SimpleNamespace(start=a, end=b),
                                     cpu_parent=parent)

    class Profile:
        def events(self):
            outer = event("cpu", -40.0, 18.0)
            warm = [event("cuda", -100.0, -99.0)] if spans else []
            return [outer, event("cpu", -30.0, -20.0, parent=outer)] + warm + [event("cuda", a, b) for a, b in spans]

    @contextmanager
    def profile(activities):
        log.append("trace " + "+".join(activities))
        yield Profile()

    profiler = types.ModuleType("torch.profiler")
    profiler.profile, profiler.ProfilerActivity = profile, types.SimpleNamespace(CUDA="cuda", CPU="cpu")
    autograd = types.ModuleType("torch.autograd")
    autograd.DeviceType = device
    torch = types.ModuleType("torch")
    torch.cuda, torch.profiler, torch.autograd = cuda, profiler, autograd
    return {"torch": torch, "torch.profiler": profiler, "torch.autograd": autograd}


class Stopwatch(unittest.TestCase):
    def setUp(self):
        self.log = []
        saved = {k: sys.modules.get(k) for k in ("torch", "torch.profiler", "torch.autograd")}

        def restore():
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v
        self.addCleanup(restore)

    def use(self, spans):
        sys.modules.update(fake_torch(self.log, spans))

    def call(self):
        self.log.append("call")

    def test_a_call_gives_its_host_time_and_its_kernels_busy_time(self):
        # two kernels overlapping by 2 us and a third after a 10 us gap: busy 6 + 4 = 10 us, the overlap once, the gap never
        self.use([(0.0, 5.0), (3.0, 6.0), (16.0, 20.0)])
        from fsla_devtools.timing import stopwatch

        timed, instrument = stopwatch.stopwatch(self.call)
        host, gpu, ran, ops = timed()
        self.assertEqual((host, gpu, instrument, ops), (0.25, 0.010, stopwatch.INSTRUMENT, []))
        # the warm launch runs inside the tracing before the window opens, and its kernel is not the call's
        self.assertEqual(self.log, ["trace cuda", "warm", "record", "call", "record"])
        # the host window is [0, 250] us; the latest kernel end lands at its end, the others keep their distance from it
        self.assertEqual(ran, [("cuda", 230.0, 235.0), ("cuda", 233.0, 236.0), ("cuda", 246.0, 250.0)])

    def test_a_call_that_launches_no_kernel_has_no_gpu_time(self):
        self.use([])
        from fsla_devtools.timing import stopwatch

        timed, _ = stopwatch.stopwatch(self.call)
        with self.assertRaisesRegex(stopwatch.StopwatchError, "launched no kernel"):
            timed()

    def test_a_session_that_traces_the_host_gets_its_top_level_operations_in_the_same_window(self):
        self.use([(0.0, 5.0), (3.0, 6.0), (16.0, 20.0)])
        from fsla_devtools.timing import stopwatch

        with mock.patch.dict(os.environ, {stopwatch.TRACE: "cuda,cpu"}):
            timed, _ = stopwatch.stopwatch(self.call)
        _, _, ran, ops = timed()
        # the host's one top-level operation (its child is not its own window), moved by the kernels' shift (230 us)
        self.assertEqual((self.log[0], ops), ("trace cuda+cpu", [("cpu", 190.0, 248.0)]))
        with mock.patch.dict(os.environ, {stopwatch.TRACE: "cpu"}), self.assertRaisesRegex(stopwatch.StopwatchError, "traces"):
            stopwatch.stopwatch(self.call)

    def test_a_session_that_traces_nothing_gets_the_end_to_end_time_alone(self):
        self.use([(0.0, 5.0)])
        from fsla_devtools.timing import stopwatch

        with mock.patch.dict(os.environ, {stopwatch.TRACE: ""}):
            timed, _ = stopwatch.stopwatch(self.call)
        self.assertEqual(timed(), (0.25, None, [], []))
        self.assertEqual(self.log, ["record", "call", "record"])

    def test_busy_counts_overlap_once_and_gaps_not_at_all(self):
        from fsla_devtools.timing import stopwatch

        self.assertEqual(stopwatch.busy([(10, 12), (0, 4), (2, 6), (5, 7)]), 9)
        self.assertEqual(stopwatch.busy([]), 0)


if __name__ == "__main__":
    unittest.main()
