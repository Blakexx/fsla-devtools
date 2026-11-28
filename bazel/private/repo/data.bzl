"""THE `data` TAG'S REPOSITORY: the data repository at one commit, by its archive's digest, its `records/` alone.
"""

#: what of a data repository's commit is data: everything else is its own graph (its gate), not this one's, and is
#: dropped; the repository's BUILD file is `data.BUILD`
_DATA = ("records",)

def _data_impl(rctx):
    name = rctx.attr.remote.rstrip("/").split("/")[-1]
    rctx.download_and_extract(
        url = "%s/archive/%s.tar.gz" % (rctx.attr.remote.rstrip("/"), rctx.attr.commit),
        sha256 = rctx.attr.sha256,
        stripPrefix = "%s-%s" % (name, rctx.attr.commit),
    )
    for entry in rctx.path(".").readdir():
        if entry.basename not in _DATA:
            rctx.delete(entry)
    rctx.file("BUILD.bazel", rctx.read(rctx.attr._build))
    return rctx.repo_metadata(reproducible = True)

DATA_ATTRS = {
    "remote": attr.string(mandatory = True, doc = "the data repository's public URL (a GitHub repository's)"),
    "commit": attr.string(mandatory = True, doc = "the commit every citation and reader takes the data at"),
    "sha256": attr.string(mandatory = True, doc = "the digest of that commit's archive"),
}

data_repo = repository_rule(
    implementation = _data_impl,
    attrs = DATA_ATTRS | {"_build": attr.label(default = "//bazel:data.BUILD")},
    doc = "The data repository at one commit, by its archive's digest: its `records/`, nothing of its graph.",
)
