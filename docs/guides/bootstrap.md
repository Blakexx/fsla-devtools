# <a id="the-bootstrap"></a>The bootstrap

A machine runs one step outside the graph, since nothing can run through `bazel` before `bazel` exists: by the
machine's own `python3`, in any FSLA checkout,

```bash
python3 bazel/bazel --bootstrap             # the pinned bazelisk under machine.tools_dir; `bazel` (front_door.bazel) linked to it
python3 bazel/bazel --bootstrap --bin-dir   # the directory `bazel`'s link is in, for a PATH that lacks it
```

A repository's `bazel/bazel` is [the stub](../specs/graph/build-graph.md#the-stub): it runs the front door of the commit the repository pins
(fetched once under the build cache, so a fresh machine needs only git and the checkout), whose `--bootstrap` is
`fsla_devtools.pinned`'s.
The bazelisk is `pins/bazelisk_pin.json`'s release, downloaded from its URL or a mirror (asked again after a server
error or a dropped connection), verified against the pin's digest and installed in its pin's folder under
`machine.tools_dir`; `front_door.bazel` (`~/.local/bin/bazel`) is linked to it. A link to another pinned release is replaced,
and anything else at that path is refused, never overwritten. A repository's own setup installs its developer tools the
same way (`fsla_devtools.pinned.ensure`: fsla's `bazel run //:init`, its Nsight releases), and its machine check reads
a release's version through `pinned.version` -- bazelisk's by its digest, since it prints none without downloading a
Bazel.
