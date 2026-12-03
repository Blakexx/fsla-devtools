"""THE MACHINE'S DISK: what keeps a development machine's disk from filling, every FSLA repository's, run through its
front door (`fsla_devtools.graph.front_door`) with no Bazel started.

- `worktrees`: the cap on live linked worktrees across the machine's repositories (`front_door.worktree_cap`), the census
  that names the clean, merged ones, and the removal that takes a worktree's Bazel output base with it
  (`bazel --worktree add|remove|list`).
- `floor`: the free-space floor (`front_door.free_floor_gb`) a build, test or run is refused under, before Bazel starts.
- `downloads`: the trim of Bazel's repository cache, the downloads unused for `front_door.downloads_max_age_days`, at most
  once a day.
- `contents`: the cap of the repository cache's extracted repositories (`front_door.repo_contents_max_gb`), least recently
  used first, never one a live server's output base links to.


Standard library only: the front door runs under the machine's `python3` before any environment exists. Docs:
docs/specs/machine/disk.md#the-machines-disk.
"""
