"""THE `pinned` TAG'S REPOSITORY: a release downloaded by its pin's digest, which fixes every byte it unpacks -- the
binary's own digest and mode follow from it, so the rule runs no tool after the download.
"""

load("//bazel/private/repo:common.bzl", "build_text")

def _pinned_impl(rctx):
    pin = json.decode(rctx.read(rctx.attr.pin))
    asset = pin["release_asset"]
    #: an archive (a .tar.gz, a .tar.xz or a wheel, a zip) unpacks from its pin's folder (`archive_root`); a bare binary lands
    #: at its `binary_path`
    wheel = asset.endswith(".whl")
    archive = "zip" if wheel else "tar.xz" if asset.endswith(".tar.xz") else "tar.gz"
    #: the release URL, then its mirrors: the same asset through the host's API, which serves it as octet-stream
    urls = [pin["release_url"]] + pin.get("mirror_urls", [])
    headers = {"Accept": ["application/octet-stream"]}
    if pin.get("asset_kind") == "binary":
        rctx.download(url = urls, sha256 = pin["asset_sha256"], output = pin["binary_path"], executable = True, headers = headers)
    else:
        rctx.download_and_extract(
            url = urls,
            sha256 = pin["asset_sha256"],
            type = archive,
            stripPrefix = pin["archive_root"],
            headers = headers,
        )
    #: the asset's digest fixes every byte it unpacks, the binary's and its mode's: nothing to check after it
    #: the repository's BUILD file names the binary by its pin
    rctx.file("BUILD.bazel", build_text(rctx, "").replace("{binary}", pin["binary_path"]))
    return rctx.repo_metadata(reproducible = True)

PINNED_ATTRS = {
    "pin": attr.label(mandatory = True, doc = "the pin: its release, digest and folder"),
    "build": attr.string(doc = "the repository's BUILD file, `{binary}` the pin's binary path"),
    "build_file": attr.label(allow_single_file = True, doc = "or a file holding it"),
}

pinned_repo = repository_rule(
    implementation = _pinned_impl,
    attrs = PINNED_ATTRS,
    doc = "A pinned release, downloaded by its pin's digest.",
)
