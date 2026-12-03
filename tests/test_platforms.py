"""The machine's execution platforms (`fsla_devtools.graph.platforms`): this machine's own from its devices, the remote
GPU platforms from `router.gpu_platforms` while an executor is named, their order (Bazel's host platform first), each
one's exec properties (its pass's key), the need sets they serve, the repository the front door injects, and its
vocabulary held to `//platforms`."""
from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fsla_devtools import config
from fsla_devtools.graph import devices, front_door, platforms

CARD = {"name": "NVIDIA GeForce RTX 3080 Ti", "uuid": "GPU-2c48d680", "driver": "610.88", "compute_cap": "8.6",
        "memory_mib": 12288}
H100 = {"name": "h100_shared", "arch": "sm_90a", "backend": "executor", "grants": ["gpu_counters", "gpu_clock_lock"],
        "exec_properties": {"Pool": "h100", "gpu_slots": "1"}}
ROOT = Path(__file__).resolve().parents[1]


class _Config(unittest.TestCase):
    """A dev config of its own, `host.json` written by `host`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = str(self.root)
        self.host()

    def tearDown(self):
        if self.old is None:
            os.environ.pop(config.POINTER, None)
        else:
            os.environ[config.POINTER] = self.old
        config.reload()
        self.tmp.cleanup()

    def host(self, **keys):
        #: the host agent's directory is the test's own, where no agent answers unless the test starts one; the router a
        #: desk that runs no step (a cache-only router, so this machine's platform holds its device: `routed_cards`)
        #: unless the test names its own
        (self.root / "host.json").write_text(json.dumps({"build_cache": str(self.root / "cache"),
                                                         "agent_dir": str(self.root / "agent"),
                                                         "router": self.desk_idle(), **keys}))
        config.reload()

    def desk_idle(self, executors: bool = False) -> dict:
        """A router whose desk runs no step, with a BuildBuddy executor where `executors` (the routes' default)."""
        bb = str(self.root / "bb.key")
        cache = [{"name": "tier", "path": str(self.root / "tier"), "size_gb": 4}]
        if executors:
            cache.append({"name": "buildbuddy", "buildbuddy": {"key_file": bb}})
        return {"cache": cache, "desk": {"reads": [c["name"] for c in cache], "writes": ["tier"]},
                "executors": [{"buildbuddy": {"key_file": bb}, "platforms": ["host"], "reads": ["buildbuddy"],
                               "writes": ["buildbuddy"]}] if executors else []}


class Platforms(_Config):
    def test_this_machine_s_platform_is_its_device_s_architecture_and_the_gpu_lock_s_exclusivity(self):
        self.assertEqual(platforms.local([CARD])["arch"], "sm_86")
        self.assertEqual(platforms.local([CARD])["grants"], ["gpu_exclusive"])
        self.assertEqual(platforms.local([{**CARD, "compute_cap": "9.0"}])["arch"], "sm_90a")
        none = platforms.local([])
        self.assertEqual((none["arch"], none["grants"]), (None, []))
        #: a capability no architecture names gives no architecture, never a refusal: its builds still run
        self.assertIsNone(platforms.local([{**CARD, "compute_cap": "8.9"}])["arch"])
        with self.assertRaises(SystemExit):
            platforms.local([CARD, {**CARD, "compute_cap": "9.0"}])

    def test_this_machine_s_grants_are_the_config_s_declaration_trusted_and_never_probed(self):
        self.assertEqual(platforms.local([CARD])["grants"], ["gpu_exclusive"])
        self.host(devices=[CARD], device_grants=["gpu_counters", "gpu_exclusive"])
        self.assertEqual(platforms.local([CARD])["grants"], ["gpu_counters", "gpu_exclusive"])
        self.host(devices=[CARD], device_grants=[])
        self.assertEqual(platforms.local([CARD])["grants"], [])
        #: the clock lock is never declared: it is granted exactly when the host agent offers it
        self.host(devices=[CARD], device_grants=["gpu_clock_lock"])
        with self.assertRaisesRegex(SystemExit, "never declared"):
            config.machine("machine.device_grants")
        self.host(devices=[CARD])
        self.assertEqual(platforms.local([CARD], offered=["gpu_lock", "lock_clock"])["grants"],
                         ["gpu_exclusive", "gpu_clock_lock"])
        self.assertIn('"@fsla_devtools//platforms:gpu_clock_lock"',
                      platforms.build_file(platforms.local([CARD], offered=["gpu_lock", "lock_clock"]), []))
        self.assertEqual(platforms.local([CARD], offered=["gpu_lock"])["grants"], ["gpu_exclusive"])
        #: with no agent answering, nothing is offered
        self.assertEqual(platforms.local([CARD])["grants"], ["gpu_exclusive"])
        #: a declaration with no device is refused where the platform is made, too
        with self.assertRaises(SystemExit):
            platforms.local([], ["gpu_exclusive"])

    def test_the_config_check_refuses_a_malformed_declaration_of_grants(self):
        for bad in (["root"], ["gpu_exclusive", "gpu_exclusive"], "gpu_exclusive", [1]):
            with self.subTest(bad=bad):
                self.host(devices=[CARD], device_grants=bad)
                with self.assertRaises(SystemExit):
                    config.machine("machine.device_grants")
        self.host(devices=[CARD], device_grants=["gpu_counters"])
        self.assertEqual(config.machine("machine.device_grants"), ["gpu_counters"])
        self.host()
        self.assertIsNone(config.machine("machine.device_grants"))
        #: grants with no device: refused by the config's own read, as an empty list is not
        self.host(device_grants=["gpu_exclusive"])
        with self.assertRaises(SystemExit):
            config.machine("machine.device_grants")
        self.host(devices=[], device_grants=["gpu_exclusive"])
        with self.assertRaises(SystemExit):
            config.machine("machine.device_grants")
        self.host(devices=[], device_grants=[])
        self.assertEqual(config.machine("machine.device_grants"), [])

    def test_a_remote_platform_is_registered_only_while_an_executor_is_named(self):
        self.host(gpu_platforms=[H100])
        self.assertEqual(platforms.remote(), [])
        self.host(gpu_platforms=[H100], router=self.desk_idle(executors=True))
        self.assertEqual([p["name"] for p in platforms.remote()], ["h100_shared"])
        self.host(gpu_platforms=[{k: v for k, v in H100.items() if k not in ("grants", "exec_properties")}],
                  router=self.desk_idle(executors=True))
        #: its exec properties are its architecture alone, which keys it
        self.assertEqual((platforms.remote()[0]["grants"], platforms.remote()[0]["exec_properties"]),
                         ([], {"gpu_arch": "sm_90a"}))

    def test_under_a_router_of_the_desk_s_cards_this_machine_s_platform_holds_no_device(self):
        #: Blake, 2026-11-29: under the router the desk is one more provider, a worker per listed GPU; a machine may
        #: list GPUs of different kinds -- so `local` runs no device test and the one-architecture refusal goes
        from fake_reach import declared

        from fsla_devtools.graph import router

        other = {**CARD, "name": "NVIDIA H100 80GB HBM3", "uuid": "GPU-1", "compute_cap": "9.0"}
        (self.root / "bb.key").write_text("")
        value = declared({"cache": [{"path": str(self.root / "tier"), "size_gb": 4},
                                    {"buildbuddy": {"key_file": str(self.root / "bb.key")}}],
                          "executors": [{"buildbuddy": {"key_file": str(self.root / "bb.key")}, "platforms": ["host"]}]})
        value["desk"] = {**value["desk"], "platforms": ["host"]}
        self.host(devices=[CARD, other], remote="router", router=value,
                  remote_exec_properties={"OSFamily": "Linux", "container-image": f"docker://{router.box_image()}"})
        own = platforms.local([CARD, other])
        self.assertEqual((own["arch"], own["grants"], own["exec_properties"]), (None, [], {}))
        #: each card kind's need sets are platforms of their own, routed like any need set (the box image theirs)
        remotes = platforms.remote()
        self.assertEqual([p["name"] for p in remotes],
                         ["sm_86", "sm_86_gpu_exclusive", "sm_90a", "sm_90a_gpu_exclusive"])
        self.assertEqual(remotes[1]["exec_properties"],
                         {"gpu_arch": "sm_86", "gpu_exclusive": "granted", "gpu_image": router.box_image()})
        self.assertIn("sm_86+gpu_device", platforms.served([own, *remotes]))
        #: a desk that runs no step keeps its device on this machine's platform: one platform, one architecture
        self.host(devices=[CARD, other])
        with self.assertRaises(SystemExit):
            platforms.local([CARD, other])

    def test_the_key_refuses_a_malformed_entry(self):
        for bad in ({**H100, "arch": "sm_89"}, {**H100, "backend": "shim"}, {**H100, "grants": ["root"]},
                    {**H100, "name": "local"}, {**H100, "name": "H100"},
                    {**H100, "exec_properties": {"gpu_devices": "[]"}},
                    {**H100, "provider": "nebius"}, {k: v for k, v in H100.items() if k != "arch"},
                    {**H100, "exec_properties": {"Pool": 1}}):
            with self.subTest(bad=bad):
                self.assertIsNotNone(platforms.invalid([bad]))
                self.host(gpu_platforms=[bad])
                with self.assertRaises(SystemExit):
                    config.machine("router.gpu_platforms")
        self.assertIsNotNone(platforms.invalid([H100, H100]))
        self.assertIsNone(platforms.invalid([H100]))
        #: Bazel's reserved prefix, which it reads as its own resource manager's request even for a remote action
        why = platforms.invalid([{**H100, "exec_properties": {"resources:gpu_share": "1"}}])
        self.assertIn("Bazel's reserved 'resources:' prefix", why)
        self.assertIn("'gpu_slots'", why)

    def test_the_build_file_holds_the_machine_s_platforms_each_keyed_by_its_exec_properties(self):
        self.host(gpu_platforms=[H100], router=self.desk_idle(executors=True))
        text = platforms.build_file(platforms.local([CARD]), platforms.remote())
        names = re.findall(r'platform\(\n    name = "([^"]+)"', text)
        self.assertEqual(names, ["local", "h100_shared"])
        self.assertIn('"Pool": "h100"', text)
        self.assertIn('"gpu_slots": "1"', text)
        #: this machine's own platform is keyed on its devices, as the config names them, its architecture and grants
        own = platforms.local([CARD])["exec_properties"]
        self.assertEqual(own, {"gpu_devices": devices.encoded([CARD]), "gpu_arch": "sm_86", "gpu_exclusive": "granted"})
        local = text.split('platform(\n    name = "local"')[1].split("\n)\n")[0]
        self.assertIn('"gpu_devices": ', local)
        #: another card, or another driver, is another key
        self.assertNotEqual(platforms.local([{**CARD, "driver": "580.1"}])["exec_properties"], own)
        #: a pool's platform carries its architecture and grants beside its own properties
        self.assertEqual(platforms.remote()[0]["exec_properties"],
                         {**H100["exec_properties"], "gpu_arch": "sm_90a", "gpu_counters": "granted",
                          "gpu_clock_lock": "granted"})
        #: a machine with no device: no key of a device
        self.assertEqual(platforms.local([])["exec_properties"], {})

    def test_the_need_sets_served_are_every_subset_of_a_platform_s_architecture_and_grants(self):
        #: a platform with an architecture has a device of it, the need `gpu_device` of no architecture in particular
        self.assertEqual(platforms.served([platforms.local([CARD])]),
                         ["gpu_device", "gpu_device+gpu_exclusive", "gpu_exclusive", "sm_86", "sm_86+gpu_device",
                          "sm_86+gpu_device+gpu_exclusive", "sm_86+gpu_exclusive"])
        self.assertEqual(platforms.served([platforms.local([])]), [])
        self.host(gpu_platforms=[H100], router=self.desk_idle(executors=True))
        sets = platforms.served([platforms.local([CARD]), *platforms.remote()])
        self.assertIn("sm_90a+gpu_counters", sets)
        self.assertIn("gpu_counters", sets)
        #: a need set holding the clock lock without exclusivity is none a test may declare (gpu.bzl's `REQUIRES`)
        self.assertNotIn("sm_90a+gpu_counters+gpu_clock_lock", sets)
        self.assertFalse([s for s in sets if "gpu_clock_lock" in s])
        whole = {**H100, "grants": ["gpu_clock_lock", "gpu_exclusive"]}
        self.assertEqual(platforms.served([whole]), [
            "gpu_clock_lock+gpu_exclusive", "gpu_device", "gpu_device+gpu_clock_lock+gpu_exclusive",
            "gpu_device+gpu_exclusive", "gpu_exclusive", "sm_90a", "sm_90a+gpu_clock_lock+gpu_exclusive",
            "sm_90a+gpu_device", "sm_90a+gpu_device+gpu_clock_lock+gpu_exclusive", "sm_90a+gpu_device+gpu_exclusive",
            "sm_90a+gpu_exclusive"])
        #: no platform has sm_90a with the GPU lock's exclusivity, nor sm_86 with the counters
        self.assertNotIn("sm_90a+gpu_exclusive", sets)
        self.assertNotIn("sm_86+gpu_counters", sets)
        #: the name is the needs' order-free set, as gpu.bzl's `need_set` writes it
        self.assertEqual(platforms.need_set(["gpu_exclusive", "gpu_counters", "sm_90a"]),
                         "sm_90a+gpu_counters+gpu_exclusive")

    def _wsl(self) -> tuple[Path, dict[str, str]]:
        """A machine root holding WSL's driver (its libraries, the store, the device node), and the mounts naming it."""
        host = self.root / "machine"
        for d in ("usr/lib/wsl/lib", "usr/lib/wsl/drivers", "dev"):
            (host / d).mkdir(parents=True, exist_ok=True)
        (host / "dev" / "dxg").touch()
        mounts = {f"host:{host}/usr/lib/wsl/lib:/usr/lib/wsl/lib": "test",
                  f"host:{host}/usr/lib/wsl/drivers:/usr/lib/wsl/drivers": "test",
                  f"host:{host}/dev/dxg:/dev/dxg": "test", f"host:{self.root}/agent": "test",
                  f"host:{self.root}/locks": "test"}
        (self.root / "agent").mkdir(exist_ok=True)
        return host, mounts

    def test_the_rc_registers_bazel_s_host_platform_first_and_this_machine_s_before_the_remote_ones(self):
        self.host(devices=[CARD], gpu_platforms=[H100], router=self.desk_idle(executors=True),
                  wsl_lib="/usr/lib/wsl/lib")
        host, mounts = self._wsl()
        lines = platforms.rc_lines(self.root / "platforms", host, mounts)
        registered = next(line for line in lines if "--extra_execution_platforms=" in line).split("=", 1)[1].split(",")
        self.assertEqual(registered, [platforms.HOST, "@host_platforms//:local", "@host_platforms//:h100_shared"])
        served = next(line for line in lines if "platforms:served=" in line)
        self.assertTrue(served.startswith("common --@fsla_devtools//platforms:served=gpu_counters,"))
        self.assertIn(",sm_86+gpu_exclusive,", served)
        injected = Path(next(line for line in lines if "--inject_repository=" in line).split("=", 2)[2])
        self.assertTrue((injected / "BUILD.bazel").is_file() and (injected / "REPO.bazel").is_file())
        #: named by its content: the same config writes the same directory, another config another
        self.assertEqual(platforms.repository(self.root / "platforms", host), injected)
        #: this machine's backend is in it, with the locks' keys of the config it reads
        self.assertIn('name = "local_toolchain"', (injected / "BUILD.bazel").read_text())
        own = json.loads((injected / "local_config" / "readers" / "agent.json").read_text())
        self.assertEqual(own["agent_dir"], str(self.root / "agent"))
        self.assertIn(platforms.LOCAL_TOOLCHAIN, next(line for line in lines if "--extra_toolchains=" in line))
        self.host(devices=[CARD], wsl_lib="/usr/lib/wsl/lib")
        self.assertNotEqual(platforms.repository(self.root / "platforms", host), injected)
        #: a lock setting is the backend's config: another one, another repository, so the tests run here rerun
        moved = platforms.repository(self.root / "platforms", host)
        self.host(devices=[CARD], wsl_lib="/usr/lib/wsl/lib", locks_trace=True)
        self.assertNotEqual(platforms.repository(self.root / "platforms", host), moved)
        #: a machine that serves nothing sets no flag: its default serves nothing
        self.host()
        lines = platforms.rc_lines(self.root / "platforms", mounts={f"host:{self.root}/agent": "test"})
        self.assertFalse([line for line in lines if "served" in line])
        #: every machine's CPU tiers read its config as an input: the flag names its file in the injected repository
        self.assertIn("common --@fsla_devtools//platforms:dev_config=@host_platforms//:local_config/readers/agent.json", lines)

    def test_the_local_backend_hands_a_device_test_its_config_and_the_driver_s_directory(self):
        text = platforms.build_file(platforms.local([CARD]), [], "/usr/lib/wsl/lib")
        backend = text.split("gpu_backend(")[1].split("\n)\n")[0]
        self.assertIn('config = "local_config/readers/agent.json"', backend)
        self.assertIn('env = {"LD_LIBRARY_PATH": "/usr/lib/wsl/lib", "TRITON_LIBCUDA_PATH": "/usr/lib/wsl/lib"}', backend)
        #: no requirement: nothing takes it out of the sandbox; the platform's strategies keep it here
        self.assertNotIn("requirements", backend)
        self.assertNotIn("env =", platforms.build_file(platforms.local([]), []).split("gpu_backend(")[1].split("\n)\n")[0])
        #: the config is the locks' keys alone
        self.host()
        self.assertEqual(sorted(json.loads(platforms.local_config())), sorted(platforms.LOCK_KEYS))
        #: every lock is the agent's: a test reads its directory, and no lock directory
        self.assertIn("agent_dir", platforms.LOCK_KEYS)
        self.assertNotIn("gpu_lock", platforms.LOCK_KEYS)
        self.assertNotIn("lock_dir", platforms.LOCK_KEYS)

    def test_under_wsl_the_sandbox_mounts_the_driver_s_libraries_its_store_and_dxg_each_at_itself(self):
        self.host(devices=[CARD], wsl_lib="/usr/lib/wsl/lib")
        host, mounts = self._wsl()
        pairs, library = platforms.driver_mounts([CARD], host)
        self.assertEqual([t for _, t in pairs], ["/usr/lib/wsl/lib", "/usr/lib/wsl/drivers", "/dev/dxg"])
        self.assertEqual(library, "/usr/lib/wsl/lib")
        lines = platforms.sandbox_lines([CARD], mounts, host)
        self.assertIn(f"build --sandbox_add_mount_pair={host}/dev/dxg:/dev/dxg", lines)
        #: the host agent's directory, its socket the one host input beside the driver and the device; nothing writable,
        #: no lock directory
        agent_dir = self.root / "agent"
        self.assertIn(f"build --sandbox_add_mount_pair={agent_dir}:{agent_dir}", lines)
        self.assertEqual([line for line in lines if "sandbox_writable_path" in line], [])
        self.assertFalse([line for line in lines if str(self.root / "locks") in line])
        self.assertEqual(lines[-1], f"build --allowed_strategies_by_exec_platform={platforms.LOCAL_RESOLVED}=linux-sandbox")
        #: no agent directory (no agent ever started): refused, never a sandbox whose GPU lock cannot be taken
        agent_dir.rmdir()
        with self.assertRaisesRegex(SystemExit, "bazel --agent start"):
            platforms.sandbox_lines([CARD], mounts, host)
        agent_dir.mkdir()
        #: the store absent: refused, never a sandbox whose CUDA finds no driver
        (host / "usr/lib/wsl/drivers").rmdir()
        with self.assertRaises(SystemExit):
            platforms.driver_mounts([CARD], host)

    def test_on_linux_the_sandbox_mounts_the_nodes_and_the_driver_s_libraries_of_its_version_onto_placeholders(self):
        self.host(devices=[CARD])
        (self.root / "agent").mkdir()
        host = self.root / "machine"
        lib = host / "usr/lib/x86_64-linux-gnu"
        lib.mkdir(parents=True)
        (host / "dev").mkdir()
        for node in ("nvidia0", "nvidiactl", "nvidia-uvm", "null"):
            (host / "dev" / node).touch()
        for name in ("libcuda.so.610.88", "libnvidia-ml.so.610.88", "libnvidia-ptxjitcompiler.so.610.88",
                     "libcudadebugger.so.610.88", "libnvidia-ml.so.580.1", "libz.so.1.2.11"):
            (lib / name).write_text(name)
        (lib / "libcuda.so.1").symlink_to("libcuda.so.610.88")
        (lib / "libnvidia-ml.so.1").symlink_to("libnvidia-ml.so.610.88")
        (lib / "libz.so.1").symlink_to("libz.so.1.2.11")
        pairs, library = platforms.driver_mounts([CARD], host)
        self.assertEqual(library, platforms.DRIVER_DIR)
        self.assertEqual(sorted(t for _, t in pairs if t.startswith("/dev/")),
                         ["/dev/nvidia-uvm", "/dev/nvidia0", "/dev/nvidiactl"])
        libraries = {t: s for s, t in pairs if not t.startswith("/dev/")}
        self.assertEqual(sorted(libraries), [f"{platforms.DRIVER_DIR}/{n}" for n in (
            "libcuda.so.1", "libcuda.so.610.88", "libnvidia-ml.so.1", "libnvidia-ml.so.610.88",
            "libnvidia-ptxjitcompiler.so.610.88")])
        #: a link is mounted as the file it names; another driver's version, the debugger and the system's are not
        self.assertEqual(libraries[f"{platforms.DRIVER_DIR}/libcuda.so.1"], str(lib / "libcuda.so.610.88"))
        #: the real allowlist names every one of them on a real machine's paths
        allow = json.loads((ROOT / "bazel" / "hermetic.json").read_text())["mounts"]
        for source, target in pairs:
            real = "/" + str(Path(source).relative_to(host))
            self.assertTrue(platforms.declared((real, target), allow), (real, target))
        self.assertFalse(platforms.declared(("/srv/elsewhere/libcuda.so.1", f"{platforms.DRIVER_DIR}/libcuda.so.1"), allow))
        system = ("/usr/lib/x86_64-linux-gnu/libz.so.1", f"{platforms.DRIVER_DIR}/libz.so.1")
        self.assertFalse(platforms.declared(system, allow))
        self.assertFalse(platforms.declared(("/usr/lib/x86_64-linux-gnu/libcuda.so.1", "/usr/lib/libcuda.so.1"), allow))
        #: the placeholders are made on the machine, empty
        mounts = {f"host:{host}/dev/*:/dev/": "test", f"host:{lib}/*:{platforms.DRIVER_DIR}/": "test",
                  f"host:{self.root}/agent": "test", f"host:{self.root}/locks": "test"}
        platforms.sandbox_lines([CARD], mounts, host)
        placeholder = host / platforms.DRIVER_DIR.lstrip("/") / "libcuda.so.1"
        self.assertEqual(placeholder.read_text(), "")
        #: a mount no entry names is refused
        with self.assertRaises(SystemExit):
            platforms.sandbox_lines([CARD], {f"host:{host}/dev/*:/dev/": "test", f"host:{self.root}/agent": "test",
                                             f"host:{self.root}/locks": "test"}, host)
        #: no libcuda of the configured driver: refused
        with self.assertRaises(SystemExit):
            platforms.driver_mounts([{**CARD, "driver": "620.1"}], host)

    def test_the_real_allowlist_names_the_desk_s_wsl_driver_and_the_default_agent_directory_and_no_lock_directory(self):
        allow = json.loads((ROOT / "bazel" / "hermetic.json").read_text())["mounts"]
        for path in ("/usr/lib/wsl/lib", "/usr/lib/wsl/drivers", "/dev/dxg", "/dev/nvidia0", "/dev/nvidia-uvm",
                     config.MACHINE["agent"]["agent_dir"].default):
            self.assertTrue(platforms.declared((path, path), allow), path)
        locks = "/tmp/fsla-locks"
        self.assertFalse(platforms.declared((locks, locks), allow))
        self.assertFalse(platforms.declared(("/usr/lib/wsl", "/usr/lib/wsl"), allow))
        self.assertFalse(platforms.declared(("/srv", "/srv"), allow))

    def test_a_machine_with_no_device_mounts_the_agent_s_directory_alone_and_keeps_its_platform_in_the_sandbox(self):
        self.assertEqual(platforms.driver_mounts([]), ([], None))
        agent_dir = self.root / "agent"
        agent_dir.mkdir()
        #: a CPU tier's shards take the quiet lock through its socket; no driver, no device node, nothing writable
        self.assertEqual(platforms.sandbox_lines([], {f"host:{agent_dir}": "test"}),
                         [f"build --sandbox_add_mount_pair={agent_dir}:{agent_dir}",
                          "build --strategy=ResultsStore=linux-sandbox",
                          f"build --allowed_strategies_by_exec_platform={platforms.LOCAL_RESOLVED}=linux-sandbox"])
        with self.assertRaises(SystemExit):
            platforms.sandbox_lines([], {})
        #: no agent ever started here: refused, never a sandbox whose quiet lock cannot be taken
        agent_dir.rmdir()
        with self.assertRaisesRegex(SystemExit, "bazel --agent start"):
            platforms.sandbox_lines([], {f"host:{agent_dir}": "test"})

    def test_the_store_s_records_are_mounted_writable_at_the_fixed_path_and_route_the_store_step_here_alone(self):
        agent_dir, host = self.root / "agent", self.root / "machine"
        agent_dir.mkdir()
        store = self.root / "fsla-results"
        mounts = {f"host:{agent_dir}": "test", f"host:*/records:{platforms.RESULTS_RECORDS}": "test"}
        #: no store named, or a checkout without records/: nothing of it is mounted, no platform carries the constraint
        self.assertIsNone(platforms.results_mount(host))
        (self.root / "store.json").write_text(json.dumps({"root": str(store)}))
        config.reload()
        self.assertIsNone(platforms.results_mount(host))
        (host / str(store).lstrip("/") / "records").mkdir(parents=True)
        self.assertEqual(platforms.results_mount(host), (f"{store}/records", platforms.RESULTS_RECORDS))
        lines = platforms.sandbox_lines([], mounts, host)
        self.assertIn(f"build --sandbox_add_mount_pair={store}/records:{platforms.RESULTS_RECORDS}", lines)
        self.assertIn(f"build --sandbox_writable_path={platforms.RESULTS_RECORDS}", lines)
        #: the placeholder Bazel mounts onto, made on the machine
        self.assertTrue((host / platforms.RESULTS_RECORDS.lstrip("/")).is_dir())
        #: the real allowlist names it wherever the store's checkout is, and at the fixed path alone
        allow = json.loads((ROOT / "bazel" / "hermetic.json").read_text())["mounts"]
        self.assertTrue(platforms.declared(("/srv/data/fsla-results/records", platforms.RESULTS_RECORDS), allow))
        self.assertFalse(platforms.declared(("/srv/data/fsla-results/records", "/srv/data/fsla-results/records"), allow))
        self.assertFalse(platforms.declared(("/srv/data/fsla-results", platforms.RESULTS_RECORDS), allow))
        #: this machine's platform carries the constraint, no other; the flag makes a store target compatible
        text = platforms.build_file(platforms.local([], results=True), [{"name": "pool", "arch": "sm_90a", "grants": [],
                                                                        "backend": "executor", "exec_properties": {}}])
        own, pool = text.split('platform(\n    name = "local"')[1].split("platform(")[0], text.split('name = "pool"')[1]
        self.assertIn(f'"{platforms.MODULE}:{platforms.RESULTS_CONSTRAINT}"', own)
        self.assertNotIn(platforms.RESULTS_CONSTRAINT, pool)
        self.assertNotIn(platforms.RESULTS_CONSTRAINT, platforms.build_file(platforms.local([]), []))
        lines = platforms.rc_lines(self.root / "platforms", host, mounts)
        self.assertIn(f"common --{platforms.MODULE}:{platforms.RESULTS_FLAG}", lines)
        #: the store's identity, an input of every store step: the records mounted and the checkout's HEAD (none here)
        self.assertIn(f"common --{platforms.MODULE}:{platforms.RESULTS_IDENTITY_FLAG}=@host_platforms//:"
                      f"{platforms.RESULTS_IDENTITY}", lines)
        where = platforms.repository(self.root / "platforms", host)
        self.assertEqual(json.loads((where / platforms.RESULTS_IDENTITY).read_text()),
                         {"records": f"{store}/records", "head": None})
        #: another store is another identity, so its steps run again
        other = self.root / "other-results"
        (host / str(other).lstrip("/") / "records").mkdir(parents=True)
        (self.root / "store.json").write_text(json.dumps({"root": str(other)}))
        config.reload()
        self.assertNotEqual(platforms.repository(self.root / "platforms", host), where)
        values = set(re.findall(r'constraint_value\(\n    name = "([^"]+)"', (ROOT / "platforms" / "BUILD.bazel").read_text()))
        self.assertIn(platforms.RESULTS_CONSTRAINT, values)

    def test_the_store_step_resolves_the_sandbox_under_the_router_s_spawn_strategies(self):
        """The store step, on this machine's platform, resolves to linux-sandbox under the router's spawn strategies, and
        no other action's strategies move. Bazel 9.3.1's choice, modelled: the mnemonic's last `--strategy`, else the
        last `--spawn_strategy`, kept where the spawn's platform's `--allowed_strategies_by_exec_platform` names it."""
        def option(lines: list[str], flag: str) -> str | None:
            found = [line.split(flag, 1)[1] for line in lines if flag in line]
            return found[-1] if found else None

        def strategies(lines: list[str], mnemonic: str, platform: str | None) -> list[str]:
            named = option(lines, f"--strategy={mnemonic}=") or option(lines, "--spawn_strategy=")
            allowed = option(lines, f"--allowed_strategies_by_exec_platform={platform}=") if platform else None
            return [s for s in named.split(",") if allowed is None or s in allowed.split(",")]

        agent_dir, host = self.root / "agent", self.root / "machine"
        agent_dir.mkdir()
        store = self.root / "fsla-results"
        (host / str(store).lstrip("/") / "records").mkdir(parents=True)
        (self.root / "store.json").write_text(json.dumps({"root": str(store)}))
        config.reload()
        mounts = {f"host:{agent_dir}": "test", f"host:*/records:{platforms.RESULTS_RECORDS}": "test"}
        #: the rc's order: the workspace's, then the front door's under the router (its spawn strategies, the platforms)
        workspace = (ROOT / ".bazelrc").read_text().splitlines()
        lines = workspace + [f"build {front_door.REMOTE_STRATEGY}", *platforms.rc_lines(self.root / "platforms", host,
                                                                                      mounts)]
        self.assertIn(f"common --{platforms.MODULE}:{platforms.RESULTS_FLAG}", lines)
        #: the store step, on this machine's platform, has the sandbox, and nothing else
        self.assertEqual(strategies(lines, platforms.STORE_MNEMONIC, platforms.LOCAL_RESOLVED), ["linux-sandbox"])
        #: its own strategy is what gives it one: the platform keeps nothing of `remote,local`
        self.assertEqual(strategies([x for x in lines if x != platforms.STORE_STRATEGY], platforms.STORE_MNEMONIC,
                                    platforms.LOCAL_RESOLVED), [])
        #: no other action's strategies move: the router's, the one mnemonic line the store step's
        self.assertEqual(strategies(lines, "Genrule", None), ["remote", "local"])
        self.assertEqual([x for x in lines if "--strategy=" in x], [platforms.STORE_STRATEGY])
        self.assertEqual(platforms.STORE_STRATEGY, "build --strategy=ResultsStore=linux-sandbox")

    def test_the_vocabulary_is_the_platforms_package_s(self):
        text = (ROOT / "platforms" / "BUILD.bazel").read_text()
        values = set(re.findall(r'constraint_value\(\n    name = "([^"]+)"', text))
        self.assertLessEqual({*platforms.ARCHS.values(), *platforms.GRANTS, "gpu_none"}, values)
        self.assertLessEqual({f"backend_{b}" for b in (*platforms.BACKENDS, "local")}, values)
        self.assertIn('toolchain_type(name = "backend")', text)
        self.assertIn('name = "served"', text)
        self.assertIn("need_set_targets()", text)


class FrontDoorPlatforms(_Config):
    def setUp(self):
        super().setUp()
        #: the real allowlist, and the test's agent directory beside its entries: the sandbox mounts it
        allow = json.loads(platforms.ALLOWLIST.read_text())
        allow["mounts"][f"host:{self.root}/agent"] = "test"
        (self.root / "agent").mkdir()
        (self.root / "hermetic.json").write_text(json.dumps(allow))
        patch = mock.patch.object(platforms, "ALLOWLIST", self.root / "hermetic.json")
        patch.start()
        self.addCleanup(patch.stop)

    def _workspace(self, module: str) -> Path:
        workspace = self.root / "workspace"
        workspace.mkdir(exist_ok=True)
        (workspace / "MODULE.bazel").write_text(module)
        return workspace

    def test_a_workspace_that_depends_on_the_module_registers_the_machine_s_platforms(self):
        text = front_door.workspace_rc(self._workspace('bazel_dep(name = "fsla_devtools", version = "0.1.0")\n')).read_text()
        self.assertIn("--extra_execution_platforms=", text)
        self.assertIn("--inject_repository=host_platforms=", text)

    def test_the_module_s_own_workspace_registers_them_and_overrides_nothing(self):
        module = '"""doc"""\n\nmodule(name = "fsla_devtools", version = "0.1.0")\n'
        text = front_door.workspace_rc(self._workspace(module)).read_text()
        self.assertIn("--extra_execution_platforms=", text)
        self.assertNotIn("--override_module", text)
        self.assertNotIn("--workspace_status_command", text)

    def test_a_build_by_its_own_pins_registers_none(self):
        workspace = self._workspace('bazel_dep(name = "fsla_devtools", version = "0.1.0")\n')
        with mock.patch.dict(os.environ, {front_door.OWN_PINS: "1"}):
            text = front_door.workspace_rc(workspace).read_text()
        self.assertNotIn("--extra_execution_platforms", text)


if __name__ == "__main__":
    unittest.main()


class UnservedHint(_Config):
    """A directly requested device test no platform serves is refused by Bazel with a bare constraint name; the front door
    adds what to do about it."""

    BAZEL = ("ERROR: Target //tests:unit_cuda is incompatible and cannot be built, but was explicitly requested.\n"
             "  //tests:unit_cuda   <-- target platform (@@platforms//host:host) didn't satisfy constraint "
             "@@fsla_devtools+//platforms:no_platform_serves_sm_90a\n")

    def test_it_names_the_machine_s_platforms_and_the_keys_that_add_one(self):
        self.host(devices=[CARD], gpu_platforms=[H100])
        with mock.patch.object(devices, "configured", return_value=[CARD]):
            text = platforms.unserved_hint(self.BAZEL)
        self.assertIn("serves sm_90a", text)
        self.assertIn("local (sm_86+gpu_exclusive)", text)
        self.assertIn("router.gpu_platforms names: h100_shared", text)
        self.assertIn("only while the router serves an executor", text)
        self.assertIn("router executors (router.router.executors): none", text)
        #: a provider's box is the router's to start, at dispatch: nothing to start by hand
        self.assertIn("starts its box on demand", text)
        self.assertNotIn("bazel --gpu start", text)

    def test_a_machine_with_no_device_says_it_has_no_platform(self):
        with mock.patch.object(devices, "configured", return_value=[]):
            text = platforms.unserved_hint(self.BAZEL)
        self.assertIn("this machine's platforms: none", text)
        self.assertIn("router.gpu_platforms names: none", text)

    def test_other_output_has_no_hint(self):
        self.assertIsNone(platforms.unserved_hint("ERROR: no such target //x:y\n"))
        self.assertIsNone(platforms.unserved_hint("no_platform_serves_sm_90a mentioned in a log, nothing refused"))

    def test_the_front_door_prints_it_after_a_failed_run_that_ends_so_and_passes_stderr_through(self):
        import io
        import sys

        script = f"import sys; sys.stderr.write({self.BAZEL!r}); sys.exit(1)"
        out = io.BytesIO()
        with mock.patch.object(devices, "configured", return_value=[]):
            code = front_door._wait([sys.executable, "-c", script], err=out)
        text = out.getvalue().decode()
        self.assertEqual(code, 1)
        self.assertTrue(text.startswith(self.BAZEL))
        self.assertIn("starts its box on demand", text.split(self.BAZEL, 1)[1])
        #: a run that succeeds, or fails otherwise, prints nothing more
        for script, want in (("import sys; sys.stderr.write('fine\\n')", 0), ("import sys; sys.exit(3)", 3)):
            out = io.BytesIO()
            self.assertEqual(front_door._wait([sys.executable, "-c", script], err=out), want)
            self.assertNotIn(b"front door:", out.getvalue())


class Announced(unittest.TestCase):
    def test_a_box_started_for_the_command_is_printed_on_its_output_and_another_command_s_is_not(self):
        import io
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "placements.jsonl"
            log.write_text(json.dumps({"op": "start", "command": "mine", "provider": "old"}) + "\n")
            out = io.BytesIO()
            note = front_door.Announcer("mine", out, log)
            note.start()
            rows = [{"op": "start", "command": "other", "provider": "modal"},
                    {"op": "place", "command": "mine"},
                    {"op": "start", "command": "mine", "provider": "nebius", "program": "//t:h100_recording",
                     "step": "d" * 20, "needs": ["gpu_counters"], "box": "fsla-box-nebius-<time>-abc"}]
            with open(log, "a") as f:
                f.write("".join(json.dumps(r) + "\n" for r in rows))
            note.finish()
            text = out.getvalue().decode()
            self.assertEqual(text.count("gpu: starting"), 1)
            for word in ("nebius", "//t:h100_recording", "gpu_counters", "fsla-box-nebius-<time>-abc"):
                self.assertIn(word, text)
            self.assertNotIn("old", text)
            self.assertNotIn("modal", text)
