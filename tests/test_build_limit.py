"""The build's limit (`fsla_devtools.graph.build_limit`) where it can be held without systemd: on a fake process table,
a fake lock table and a fake cgroup tree, never a live slice (the live one is `fsla_devtools.graph.limit_trial`).

- The budget is sized from the machine: its CPUs less the headroom, MemoryHigh its memory less the reserve (a quarter
  where the machine names none), MemoryMax a little above, MemorySwapMax the swap cap (a third of the swap where it
  names none, never past it); the slice's unit file and each server's `--local_resources` say it, and a reserve that
  leaves the builds too little is refused.
- The router's slice and the slice above it hold the router's MemoryLow; its supervisor starts in a scope of that slice
  holding it too under "machine" (refused where the user manager does not answer), and as it is under "server".
- The slice's cgroup nests under the slice its name's prefix names; a workspace's scope is one leaf of it, which its
  server's startup option names under "machine" and nothing names under "server".
- The process table's Bazel servers are found with their workspace, output base and cgroup; one is busy while its output
  base's lock is held.
- Under "server" a command is refused while another server is busy, naming "machine"; never for its own workspace's
  server, or under the override.
- The machine check's rows: under "server" one row; under "machine" each missing piece -- systemd, the delegated
  controllers, the slice's unit and limits, a server outside its scope, a reserve below the router's MemoryLow, the
  router's units and their MemoryLow, the system's levels' MemoryLow, a router running outside its slice -- red with
  its fix.
- `dev_slice` refuses under "server", and under "machine" writes the unit even before the user manager answers.
`python -m unittest tests.test_build_limit`"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from fsla_devtools import config
from fsla_devtools.graph import build_limit as bl

UID = os.getuid()


class Limit(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        saved = {k: os.environ.get(k) for k in (config.POINTER, "XDG_CONFIG_HOME", bl.OVERRIDE)}

        def restore():
            for k, v in saved.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
            config.reload()

        self.addCleanup(restore)
        os.environ.pop(bl.OVERRIDE, None)
        os.environ["XDG_CONFIG_HOME"] = str(self.tmp / "xdg")
        self.mode("server")
        self.meminfo = self.tmp / "meminfo"
        self.meminfo.write_text("MemTotal:       24576000 kB\nMemFree:         1000 kB\nSwapTotal:       6291456 kB\n")
        self.b = bl.budget(cpus=16, meminfo=self.meminfo)

    def mode(self, which: str, **host) -> None:
        root = self.tmp / f"config-{which}"
        root.mkdir(exist_ok=True)
        (root / "host.json").write_text(json.dumps({"build_limit": which, "gpu_shared_slots": 2, **host}))
        os.environ[config.POINTER] = str(root)
        config.reload()

    def fake_server(self, proc: Path, pid: int, workspace: Path, cgroup: str) -> Path:
        output_base = self.tmp / f"ob{pid}"
        output_base.mkdir()
        (output_base / "lock").write_text("pid=1\nowner=client\n")
        entry = proc / str(pid)
        entry.mkdir(parents=True)
        argv = ["bazel(x)", "-XX:+UseParallelGC", "-jar", "/install/abc/A-server.jar", f"--output_base={output_base}",
                f"--workspace_directory={workspace}", "--max_idle_secs=10800"]
        (entry / "cmdline").write_bytes(b"\0".join(w.encode() for w in argv) + b"\0")
        (entry / "cgroup").write_text(f"0::{cgroup}\n")
        return output_base

    @staticmethod
    def locks_holding(path: Path, at: Path) -> Path:
        st = path.stat()
        at.write_text(f"1: FLOCK  ADVISORY  WRITE 4242 {os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:"
                      f"{st.st_ino} 0 EOF\n")
        return at


class Budget(Limit):
    def test_the_budget_is_the_machines_less_its_headroom(self):
        self.assertEqual(self.b, bl.Budget(cpus=14, memory_mb=18000, max_mb=19024, reserve_mb=6000, swap_mb=2048))

    def test_a_stated_reserve_is_what_the_builds_leave(self):
        self.mode("machine", build_reserve_gb=6.5)
        self.assertEqual(bl.budget(cpus=16, meminfo=self.meminfo),
                         bl.Budget(cpus=14, memory_mb=24000 - 6656, max_mb=24000 - 6656 + bl.MAX_ABOVE_MB,
                                   reserve_mb=6656, swap_mb=2048))
        self.mode("machine", build_reserve_gb=23.5)
        with self.assertRaisesRegex(SystemExit, "build_reserve_gb 23.5 leaves the builds"):
            bl.budget(cpus=16, meminfo=self.meminfo)

    def test_a_stated_swap_cap_is_the_builds_never_past_the_machines_swap(self):
        self.mode("machine", build_swap_gb=1.5)
        self.assertEqual(bl.budget(cpus=16, meminfo=self.meminfo).swap_mb, 1536)
        self.mode("machine", build_swap_gb=64)
        self.assertEqual(bl.budget(cpus=16, meminfo=self.meminfo).swap_mb, 6144)
        self.meminfo.write_text("MemTotal:       24576000 kB\n")
        self.assertEqual(bl.budget(cpus=16, meminfo=self.meminfo).swap_mb, 0)

    def test_the_slices_unit_and_each_servers_share_say_it(self):
        unit = bl.slice_unit(self.b)
        for line in ("[Slice]", "MemoryHigh=18000M", "MemoryMax=19024M", "MemorySwapMax=2048M", "CPUQuota=1400%"):
            self.assertIn(line + "\n", unit)
        self.assertEqual(bl.resources(self.b), ["--local_resources=cpu=14", "--local_resources=memory=18000",
                                                "--local_resources=gpu=2"])

    def test_the_router_units_hold_its_memory_low(self):
        units = bl.units(self.b)
        self.assertEqual(list(units), [bl.SLICE, bl.PARENT, bl.ROUTER_SLICE])
        for name in (bl.PARENT, bl.ROUTER_SLICE):
            self.assertIn(f"[Slice]\nMemoryAccounting=yes\nMemoryLow={bl.ROUTER_LOW_MB}M\n", units[name])


class Paths(Limit):
    def test_the_slice_nests_under_its_prefix_and_a_workspace_has_one_leaf(self):
        uid = 1000
        self.assertEqual(bl.slice_cgroup(uid), f"/user.slice/user-{uid}.slice/user@{uid}.service/fsla.slice/fsla-build.slice")
        ws = self.tmp / "ws"
        ws.mkdir()
        leaf = bl.server_cgroup(ws, 1000)
        self.assertTrue(leaf.startswith(bl.slice_cgroup(1000) + "/fsla-bazel-") and leaf.endswith(".scope"))
        self.assertEqual(bl.scope(ws), bl.scope(ws / "."))
        self.assertNotEqual(bl.scope(ws), bl.scope(self.tmp))

    def test_the_startup_option_names_the_leaf_under_machine_and_nothing_under_server(self):
        ws = self.tmp
        self.assertEqual(bl.startup(ws), [])
        self.assertEqual(bl.in_slice(["make"]), ["make"])
        self.mode("machine")
        self.assertEqual(bl.startup(ws), [f"--experimental_cgroup_parent={bl.server_cgroup(ws)}"])
        self.assertEqual(bl.in_slice(["make"])[:3], ["systemd-run", "--user", "--scope"])
        self.assertIn(f"--slice={bl.SLICE}", bl.in_slice(["make"]))

    def test_the_router_starts_in_its_slice_holding_its_memory_low_under_machine_alone(self):
        serve = ["python3", "-m", "fsla_devtools.graph.router", "serve"]
        self.assertEqual(bl.in_router_slice(serve), serve)
        self.mode("machine")
        up = bl.manager_up
        self.addCleanup(setattr, bl, "manager_up", up)
        bl.manager_up = lambda: True
        cmd = bl.in_router_slice(serve)
        self.assertEqual(cmd[:3], ["systemd-run", "--user", "--scope"])
        self.assertIn(f"--slice={bl.ROUTER_SLICE}", cmd)
        self.assertIn(f"--property=MemoryLow={bl.ROUTER_LOW_MB}M", cmd)
        self.assertEqual(cmd[cmd.index("--") + 1:], serve)
        self.assertEqual(bl.slice_cgroup(1000, bl.ROUTER_SLICE), bl.manager_cgroup(1000) + "/fsla.slice/fsla-router.slice")
        bl.manager_up = lambda: False
        with self.assertRaisesRegex(SystemExit, "user manager does not answer, so the router cannot start"):
            bl.in_router_slice(serve)

    def test_a_mode_outside_the_two_is_refused(self):
        self.mode("slice")
        with self.assertRaisesRegex(SystemExit, "one of"):
            bl.mode()


class Servers(Limit):
    def test_the_servers_are_found_and_one_is_busy_while_its_lock_is_held(self):
        proc = self.tmp / "proc"
        (proc / "1").mkdir(parents=True)
        (proc / "1" / "cmdline").write_bytes(b"/sbin/init\0")
        (proc / "1" / "cgroup").write_text("0::/init.scope\n")
        a = self.fake_server(proc, 101, self.tmp / "a", "/non-systemd")
        self.fake_server(proc, 102, self.tmp / "b", "/x.scope")
        found = bl.servers(proc)
        self.assertEqual([(s.pid, s.workspace.name, s.cgroup) for s in found],
                         [(101, "a", "/non-systemd"), (102, "b", "/x.scope")])
        locks = self.locks_holding(a / "lock", self.tmp / "locks")
        self.assertEqual([bl.busy(s, locks) for s in found], [True, False])


class Refusal(Limit):
    def setUp(self):
        super().setUp()
        self.proc = self.tmp / "proc"
        self.mine = self.tmp / "mine"
        self.mine.mkdir()
        other = self.fake_server(self.proc, 201, self.tmp / "other", "/non-systemd")
        own = self.fake_server(self.proc, 202, self.mine, "/non-systemd")
        self.locks = self.tmp / "locks"
        self.locks.write_text(self.locks_holding(other / "lock", self.tmp / "l1").read_text()
                              + self.locks_holding(own / "lock", self.tmp / "l2").read_text())

    def test_another_busy_server_is_refused_naming_machine(self):
        with self.assertRaisesRegex(SystemExit, r'another Bazel server is building.*"build_limit": "machine"'):
            bl.refuse_busy(self.mine, proc=self.proc, locks=self.locks)

    def test_the_override_says_why_and_passes(self):
        os.environ[bl.OVERRIDE] = "the other build stops now"
        bl.refuse_busy(self.mine, proc=self.proc, locks=self.locks)

    def test_its_own_server_is_never_refused(self):
        bl.refuse_busy(self.mine, proc=self.proc, locks=self.locks.parent / "l2")


class Checks(Limit):
    def machine(self) -> dict:
        self.mode("machine")
        sysfs = self.tmp / "sys"
        manager = sysfs / bl.manager_cgroup().lstrip("/")
        manager.mkdir(parents=True)
        (manager / "cgroup.controllers").write_text("cpuset cpu io memory pids\n")
        group = sysfs / bl.slice_cgroup().lstrip("/")
        group.mkdir(parents=True)
        (group / "memory.high").write_text(f"{18000 * 1024 * 1024}\n")
        (group / "memory.max").write_text(f"{19024 * 1024 * 1024}\n")
        (group / "memory.swap.max").write_text(f"{2048 * 1024 * 1024}\n")
        (group / "cpu.max").write_text("1400000 100000\n")
        low = f"{bl.ROUTER_LOW_MB * 1024 * 1024}\n"
        for cgroup in [c for _, c in bl.ancestors()] + [bl.slice_cgroup(name=n) for n in (bl.PARENT, bl.ROUTER_SLICE)]:
            (sysfs / cgroup.lstrip("/")).mkdir(parents=True, exist_ok=True)
            (sysfs / cgroup.lstrip("/") / "memory.low").write_text(low)
        units = self.tmp / "units"
        units.mkdir()
        for name, text in bl.units(self.b).items():
            (units / name).write_text(text)
        run = self.tmp / "run"
        run.mkdir()
        proc = self.tmp / "proc"
        proc.mkdir()
        return {"sys_cgroup": sysfs, "run_systemd": run, "proc": proc, "unit": units / bl.SLICE, "up": True,
                "b": self.b, "router_state": self.tmp / "no-router" / "state.json"}

    @staticmethod
    def red(rows) -> list[tuple[str, str]]:
        return [(what, fix) for ok, what, fix in rows if not ok]

    def test_server_mode_is_one_row(self):
        rows = bl.checks(proc=self.tmp, b=self.b)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0][0] and '"server"' in rows[0][1])

    def test_a_whole_machine_setup_is_green(self):
        self.assertEqual(self.red(bl.checks(**self.machine())), [])

    def test_no_systemd_names_the_wsl_line(self):
        paths = self.machine()
        paths["run_systemd"] = self.tmp / "absent"
        (what, fix), = self.red(bl.checks(**paths))
        self.assertIn("systemd runs", what)
        self.assertIn("[boot] systemd=true", fix)

    def test_undelegated_controllers_name_the_drop_in(self):
        paths = self.machine()
        (paths["sys_cgroup"] / bl.manager_cgroup().lstrip("/") / "cgroup.controllers").write_text("memory pids\n")
        (what, fix), = self.red(bl.checks(**paths))
        self.assertIn("delegated", what)
        self.assertIn(str(bl.DELEGATE), fix)
        self.assertIn("Delegate=cpu", fix)

    def test_a_missing_unit_and_absent_limits_name_dev_slice(self):
        paths = self.machine()
        paths["unit"].unlink()
        for name in ("memory.high", "memory.max", "memory.swap.max", "cpu.max"):
            (paths["sys_cgroup"] / bl.slice_cgroup().lstrip("/") / name).unlink()
        red = self.red(bl.checks(**paths))
        self.assertEqual(len(red), 2)
        self.assertTrue(all(fix == "bazel run //:dev_slice" for _, fix in red))

    def test_a_reserve_below_the_routers_memory_low_names_the_key(self):
        paths = self.machine()
        paths["b"] = bl.Budget(cpus=14, memory_mb=23500, max_mb=24000, reserve_mb=500, swap_mb=2048)
        paths["unit"].write_text(bl.slice_unit(paths["b"]))
        group = paths["sys_cgroup"] / bl.slice_cgroup().lstrip("/")
        (group / "memory.high").write_text(f"{23500 * 1024 * 1024}\n")
        (group / "memory.max").write_text(f"{24000 * 1024 * 1024}\n")
        (what, fix), = self.red(bl.checks(**paths))
        self.assertIn("covers the router's MemoryLow", what)
        self.assertIn("host.build_reserve_gb at least 1", fix)

    def test_the_router_units_and_their_memory_low_name_dev_slice(self):
        paths = self.machine()
        (paths["unit"].parent / bl.ROUTER_SLICE).unlink()
        (paths["sys_cgroup"] / bl.slice_cgroup(name=bl.PARENT).lstrip("/") / "memory.low").write_text("0\n")
        red = self.red(bl.checks(**paths))
        self.assertEqual(len(red), 2)
        self.assertTrue(all(fix == "bazel run //:dev_slice" for _, fix in red))
        self.assertIn(bl.ROUTER_SLICE, red[0][0])
        self.assertIn(f"{bl.PARENT} holds the router's MemoryLow", red[1][0])

    def test_the_system_levels_without_memory_low_name_the_owners_step(self):
        paths = self.machine()
        (paths["sys_cgroup"] / "user.slice" / "memory.low").write_text("0\n")
        (what, fix), = self.red(bl.checks(**paths))
        self.assertIn("user.slice 0", what)
        self.assertIn(f"sudo systemctl set-property user.slice MemoryLow={bl.ROUTER_LOW_MB}M", fix)
        self.assertIn(f"user@{UID}.service MemoryLow=", fix)

    def test_a_router_outside_its_slice_is_red_and_one_inside_is_not(self):
        paths = self.machine()
        state = self.tmp / "router" / "state.json"
        state.parent.mkdir()
        paths["router_state"] = state
        for pid, cgroup in ((401, bl.slice_cgroup(name=bl.ROUTER_SLICE) + "/run-x.scope"), (402, "/non-systemd")):
            (paths["proc"] / str(pid)).mkdir()
            (paths["proc"] / str(pid) / "cgroup").write_text(f"0::{cgroup}\n")
        state.write_text(json.dumps({"supervisor": 401}))
        self.assertEqual(self.red(bl.checks(**paths)), [])
        state.write_text(json.dumps({"supervisor": 402}))
        (what, fix), = self.red(bl.checks(**paths))
        self.assertIn("pid 402", what)
        self.assertIn("bazel --router stop", fix)

    def test_a_server_outside_its_scope_is_red_and_one_inside_is_not(self):
        paths = self.machine()
        inside, outside = self.tmp / "in", self.tmp / "out"
        self.fake_server(paths["proc"], 301, inside, bl.server_cgroup(inside))
        self.fake_server(paths["proc"], 302, outside, "/non-systemd")
        (what, fix), = self.red(bl.checks(**paths))
        self.assertIn("pid 302", what)
        self.assertIn("bazel shutdown", fix)


class Install(Limit):
    def test_it_refuses_under_server_and_writes_the_unit_under_machine(self):
        self.assertEqual(bl.install(self.b), 1)
        self.assertFalse(bl.unit_path().exists())
        self.mode("machine")
        up, bl.manager_up = bl.manager_up, lambda: False
        self.addCleanup(setattr, bl, "manager_up", up)
        self.assertEqual(bl.install(self.b), 1)
        self.assertEqual(bl.unit_path(), self.tmp / "xdg" / "systemd" / "user" / bl.SLICE)
        self.assertEqual(bl.unit_path().read_text(), bl.slice_unit(self.b))
        for name, text in bl.router_units().items():
            self.assertEqual(bl.unit_path(name).read_text(), text)


if __name__ == "__main__":
    unittest.main()
