---
id: machine/disk
spec: The front door holds the machine's disk: a cap on live worktrees and their removal with their output bases, a free-space floor under every build and a trim of the caches.
applies-to:
  - "fsla_devtools/disk/**"
---
## What

### <a id="the-machines-disk"></a>The machine's disk

A development machine fills its disk with what the checkouts leave behind: worktrees, each with a Bazel output base
(2-4 GB in fsla) that Bazel keeps after the checkout is gone, and downloads nothing deletes. Under WSL a peak is
permanent until it is undone by hand: WSL's virtual disk only grows, so its Windows drive keeps the space until the disk
is compacted. The front door holds three things against it, each read from the dev config's `host` section, none
starting a Bazel build (`fsla_devtools.disk`).

**The worktree cap.** The machine holds at most `host.worktree_cap` (16) live linked worktrees across its FSLA
repositories together: `host.repositories`, or by default every git checkout beside the main checkout of the workspace the
front door runs for (never beside the fsla-devtools it runs, a pinned commit's checkout under the build cache) whose
`origin` is one of fsla, fsla-devtools, warpline, fsla-results, fsla-bench and fsla_paper (a checkout's folder may have any name).

```bash
bazel --worktree list                          # every live linked worktree, oldest first: clean or dirty, merged or not
bazel --worktree add <path> <commit> [-b BR]   # a worktree of this checkout's repository, refused past the cap
bazel --worktree remove                        # THIS worktree, the checkout the command runs in
bazel --worktree remove <path> [--force]       # another one, by its path
```

An add wires the new worktree's hooks as its repository's main checkout has them: `core.hooksPath` set for the worktree
alone (`git config --worktree`) where the worktree does not already read it, as fsla-bench's and fsla's are set per
worktree (a repository that sets it in its shared config needs nothing).

An add past the cap is refused, and the refusal lists the worktrees that can go -- clean (no tracked change, no
untracked file), merged into their repository's default branch (`origin/HEAD`'s, else `main` or `master`) and not
locked, oldest first by when git last wrote their index -- with the command that removes one. A removal expunges the
worktree's Bazel output base first (`bazel clean --expunge` in it, which stops its server; the base is found in the
output user roots, `host.bazel_output_roots` or Bazel's default, by its `DO_NOT_BUILD_HERE`), then removes the checkout
(`git worktree remove`); a base the expunge leaves keeps the worktree. It refuses a dirty or unmerged worktree unless
named by its path with `--force`, a locked one, and a main checkout always. A repository's own worktree command creates
through `add` and keeps its own set-up steps after (fsla's `bazel run //:worktree`). The census reads git without
writing an index (`--no-optional-locks`), and an add holds the machine's `worktrees` file lock, so two adds never both
pass the cap.

**Landed worktrees go by themselves.** Before a build, test or run the front door sweeps: a worktree `add` made, with at
least one commit of its own (past the base `add` recorded in its git directory), all of whose commits are in
`origin`'s default branch (fetched, at most once in five minutes), a clean tree and no process working inside it, is
removed through the same path with its output base, and each removal is printed. A fresh worktree with no commit of its
own is never removed, nor one with unpushed commits, changes, or no recorded base (made by `git worktree add`).

**The free-space floor.** A `build`, `test` or `run` is refused before Bazel starts while a watched filesystem has less
free than `host.free_floor_gb` (30 GiB): `host.watched_filesystems`, or by default the root and, under WSL, the Windows
drive WSL's virtual disk lives on -- the mount that holds `host.windows_system32`. The refusal names each filesystem, its
free space and the floor, and what the worktree tool would free (the clean, merged worktrees and their output bases,
measured by `du`), and says when space freed inside WSL returns to the Windows drive only after a compaction. The one
override is an environment variable that says why: `DISK_FLOOR_OVERRIDE="<why>" bazel build ...` (the name the
machine's memory guard reads for its own floor). Every other command -- `clean`, `shutdown`, `query`, the worktree
tool -- runs under the floor, so a full disk can still be freed.

**The download trim.** Bazel's repository cache (`host.repository_cache`, by default `host.cold_cache`'s `repository`, else
`host.build_cache`'s `bazel/repository`: the machine's one `--repository_cache`, the archives cold; the extracted
`contents/` are its `contents/`, passed as `--repo_contents_cache` where the cache is not the default's) keeps every archive a repository rule downloads, by the sha256 the rule pins it to, and deletes
none. Every Bazel command through the front door deletes the downloads (`content_addressable/`) unused for
`host.downloads_max_age_days` (30), at most once a day (a stamp's time is all it reads when none is due), under a lock
a second trimmer does not wait for, and prints one line of what it deleted. A download is safe to delete: the next
fetch that needs it downloads it again and checks it against the same pinned digest, so a deletion costs a download,
never a different result. "Unused" is the entry's `file`'s modification time, which Bazel 9.3 updates on every cache
hit. The repo contents cache beside it (`contents/`) is Bazel's own to collect, and nothing else of a cache is deleted.
Null `host.downloads_max_age_days` trims nothing.

**Bazel's caches are bounded** (the machine's rc file, from the dev config): the shared disk cache at
`host.disk_cache_max_gb` (8 GiB, `--experimental_disk_cache_gc_max_size`), which Bazel collects once a server has
idled, and the extracted repositories in `contents/` at `host.repo_contents_max_age_days` (3 days unused,
`--repo_contents_cache_gc_max_age`), since each move of a module's pin extracts its toolkits again (the cache reached
28 GB without it). Null leaves either unbounded. An idle Bazel server exits after `host.server_idle_secs` (180, `startup --max_idle_secs`; null leaves Bazel's three
hours; a command's own `--max_idle_secs` wins, the merge queue's lanes' five minutes).

**A Bazel server returns its free heap** (T299; the machine's rc, `startup --host_jvm_args`). A server's G1 heap stays
committed at its high-water mark -- measured on idle servers, 137 to 205 MB live of 532 to 729 MB committed, in
processes of 1.6 to 2.4 GB -- and the build slice (`fsla-build.slice`) fills with it. The rc asks G1 to collect an idle
JVM periodically and to keep little free after a collection: `host.server_gc_interval_secs` (60,
`-XX:G1PeriodicGCInterval`), `host.server_heap_max_free_percent` (30, `-XX:MaxHeapFreeRatio`) and
`host.server_heap_min_free_percent` (10, `-XX:MinHeapFreeRatio`, held to the maximum at most); null leaves the JVM's
own. No heap cap: one above the biggest server buys nothing, one below risks an out-of-memory. These are startup
options, so a server running without them (or with other values) RESTARTS ONCE at its next command, and a changed key
restarts it likewise.

<a id="the-contents-cap"></a>**The contents cap.** Beside the age bound, a build, test or run through the front door trims the repo contents cache
(`contents/`) least recently used first to under `host.repo_contents_max_gb` (20 GiB), at most once an hour (a stamp's
time is all it reads when none is due), under a lock a second trimmer does not wait for, and prints one line of what it
deleted. An entry is `contents/<hash>/<uuid>` with its `<uuid>.recorded_inputs`, whose modification time (Bazel touches
it on each use) is its last use. An entry a live server's output base links to is never deleted: the trim reads each
output base's `external/` symlinks (under `host.bazel_output_roots`) for each whose `server/server.pid.txt` names a
running process. A deleted entry is extracted again when a fetch needs it. Null `host.repo_contents_max_gb` trims
nothing.

<a id="the-cache-tiers"></a>**The cache tiers** (Blake, 2026-11-29 and 2026-12-02; `fsla_devtools.disk.tiers`). The machine's caches sit on
two tiers. THE COLD TIER is the cache disk, `host.cold_cache` (null: none, every cache under `host.build_cache`), the
mount point of E:\\wsl\\fsla-cache.vhdx at `/mnt/wsl/fslacache` under WSL: Bazel's download cache and its extracted repositories
(`<cold_cache>/repository` and its `contents/`: ONE copy, where `host.repository_cache` is null) and the router's slowest local
tier (NativeLink's store, `host.router.cache`'s last path entry). THE WARM TIER is the fast disk, small and bounded by
`host.warm_cache_max_gb` (20 GiB): Bazel's disk cache (`host.disk_cache_max_gb`, 8, evicted by Bazel's own collection),
the desk worker's store (`host.router.desk.work_gb`, 6, NativeLink's `max_bytes`, least recently used first) and the router's
local tiers outside the cold disk (`size_gb`, 5 in the sample), whose bounds together stay under the limit. The desk
worker also empties its work directory when it starts ([the worker](../router/worker.md#the-one-worker)): the action
folders a crash left. No measurement set these numbers: they are the ruled design, finished.

A cold disk that is not attached (not a mount point: after a reboot, WSL has not mounted the vhdx) is REFUSED BY NAME: every
`build`, `test` or `run` through the front door, and the front door's bundle build, stops before Bazel with the disk named
and how to attach it, and a cold tier's directory is never made on the root filesystem in its place. The machine check
(`bazel run //:check`, `router.checks`) has the rows: the disk mounted; Bazel's download cache, its repo contents cache and
the router's slowest local tier under `host.cold_cache`, each failing with its path where it stands on the fast disk; a
leftover `host.build_cache/bazel/repository/content_addressable` or `contents` named by its path; the warm parts' bounds
added up against the limit (a part unbounded fails); and the warm tier's size on disk against the limit (a tenth over is a
write in flight). No row exists where `host.cold_cache` is null.

## Why

No why is stated beyond the what.
