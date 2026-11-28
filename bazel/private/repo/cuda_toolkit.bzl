"""THE `cuda_toolkit` TAG'S REPOSITORY: a pinned CUDA toolkit, NVIDIA's redistributable manifest by its digest and each
component by the manifest's.
"""

load("//bazel/private/repo:common.bzl", "build_text")

def _component(rctx, root, entry, output, license):
    """One redistributable component by the manifest's digest, its archive's own folder stripped, its LICENSE kept at
    `license` (every component carries one at the same path)."""
    folder = entry["relative_path"].rsplit("/", 1)[1].removesuffix(".tar.xz")
    rctx.download_and_extract(
        url = root + "/" + entry["relative_path"],
        sha256 = entry["sha256"],
        stripPrefix = folder,
        #: a rename comes before the folder is stripped, so the new name is under the folder too
        rename_files = {folder + "/LICENSE": folder + "/" + license},
        output = output,
    )

def _cuda_toolkit_impl(rctx):
    pin = json.decode(rctx.read(rctx.attr.pin))
    rctx.download(url = pin["manifest_url"], sha256 = pin["manifest_sha256"], output = "redistrib.json")
    redist = json.decode(rctx.read("redistrib.json"))
    root = pin["manifest_url"].rsplit("/", 1)[0]
    #: every component in one tree, as the machine's own installer lays it out, then the pin's links
    for component in pin["components"]:
        _component(rctx, root, redist[component]["linux-x86_64"], ".", "licenses/%s/LICENSE" % component)
    for link, target in pin["links"].items():
        rctx.symlink(target, link)
    #: further components each in a folder of its own, the BUILD file's to expose (their headers, their tools)
    for component, folder in rctx.attr.beside.items():
        _component(rctx, root, redist[component]["linux-x86_64"], folder, "LICENSE")
    for path in rctx.attr.delete:
        rctx.delete(path)
    rctx.file("BUILD.bazel", build_text(rctx, ""))
    return rctx.repo_metadata(reproducible = True)

CUDA_TOOLKIT_ATTRS = {
    "pin": attr.label(mandatory = True, doc = "the redistributable manifest by its digest, the components and links"),
    "beside": attr.string_dict(doc = "further components, each into the folder named"),
    "delete": attr.string_list(doc = "paths removed after the unpack"),
    "build": attr.string(doc = "the repository's BUILD file"),
    "build_file": attr.label(allow_single_file = True, doc = "or a file holding it"),
}

cuda_toolkit_repo = repository_rule(
    implementation = _cuda_toolkit_impl,
    attrs = CUDA_TOOLKIT_ATTRS,
    doc = "A pinned CUDA toolkit: NVIDIA's redistributable manifest by its digest, each component by the manifest's.",
)
