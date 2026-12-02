"""THE BUILD GRAPH'S SHARED MACHINERY, every FSLA repository's: the front door each repository's `bazel/bazel` stub runs
(`front_door`), the bundle tag's export of another workspace's timing entries and diff sides (`export`), the test
tiers' sharding plugin (`pytest_shards`) and the unittest runner that fails a suite whose discovery found no test and
runs one shard of it under Bazel's sharding (`suite`). Standard library only: the front door runs under the machine's
`python3` before any environment exists. Docs: docs/specs/graph/build-graph.md#the-build-graph.
"""
