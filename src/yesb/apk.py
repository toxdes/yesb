"""Alpine packages and repository indexes, written and signed on the host.

An .apk is three gzip streams: a signature tar, a control tar holding
.PKGINFO, and a data tar of the installed files. The signature is RSA-SHA256
over the gzipped control stream; APKINDEX.tar.gz is signed the same way over
the whole gzipped index. Keys are named after [hosting] origin.
"""

import base64
import gzip
import hashlib
import io
import os
import struct
import subprocess
import tarfile
import tempfile
import zlib
from pathlib import Path

from yesb.package import normalize, stage
from yesb.process import check_tools

KEY_ENV = "APK_PRIVATE_KEY_FILE"
SIGNATURE = ".SIGN.RSA256."
CHECKSUM = "APK-TOOLS.checksum.SHA1"
GLIBC_LOADER = "/ld-linux"


def key_name(origin):
    return f"{origin}.rsa.pub"


class ApkSigner:
    """RSA signing with the key in APK_PRIVATE_KEY_FILE, through openssl."""

    def __init__(self, key_file, origin):
        check_tools("openssl")
        self.key_file = Path(key_file)
        if not self.key_file.is_file():
            raise RuntimeError(f"{KEY_ENV}: not a file: {key_file}")
        self.name = key_name(origin)
        self.public_key = self._openssl(["rsa", "-in", str(self.key_file), "-pubout"], b"")

    def _openssl(self, arguments, data):
        result = subprocess.run(["openssl", *arguments], input=data, capture_output=True, check=False)
        if result.returncode != 0:
            raise RuntimeError(f"openssl {arguments[0]} failed: {result.stderr.decode(errors='replace').strip()}")
        return result.stdout

    def sign(self, data):
        return self._openssl(["dgst", "-sha256", "-sign", str(self.key_file)], data)

    def verify(self, signature, data):
        with tempfile.TemporaryDirectory(prefix="yesb-apk-") as directory:
            key, sig = Path(directory) / "key.pub", Path(directory) / "sig"
            key.write_bytes(self.public_key)
            sig.write_bytes(signature)
            result = subprocess.run(
                ["openssl", "dgst", "-sha256", "-verify", str(key), "-signature", str(sig)],
                input=data, capture_output=True, check=False,
            )
        return result.returncode == 0

    def signed(self, data):
        """data with this key's signature stream in front."""
        return signature_stream(self.name, self.sign(data)) + data


def signer_from_env(origin):
    path = os.environ.get(KEY_ENV)
    return ApkSigner(path, origin) if path else None


def cut_tar(members):
    """A tar of (TarInfo, bytes) without the end-of-archive blocks, as apk requires for these streams."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for info, data in members:
            archive.addfile(info, io.BytesIO(data))
        length = buffer.tell()
    return buffer.getvalue()[:length]


def member(name, data, epoch=0):
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode = len(data), epoch, 0o644
    info.uname = info.gname = "root"
    return info


def compress(data):
    return gzip.compress(data, 9, mtime=0)


def signature_stream(name, signature):
    return compress(cut_tar([(member(SIGNATURE + name, signature), signature)]))


def gzip_streams(data):
    """Split concatenated gzip streams into (compressed, uncompressed) pairs."""
    streams, position = [], 0
    while position < len(data):
        decompressor = zlib.decompressobj(31)
        raw = decompressor.decompress(data[position:]) + decompressor.flush()
        used = len(data) - position - len(decompressor.unused_data)
        streams.append((data[position:position + used], raw))
        position += used
    return streams


def data_stream(root, epoch):
    """The gzipped data tar: sorted, root-owned, with the per-file SHA-1 apk-tools 3 requires."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for path in sorted(root.rglob("*")):
            info = archive.gettarinfo(path, str(path.relative_to(root)))
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            info.mtime = epoch
            if info.isreg():
                content = path.read_bytes()
                info.pax_headers = {CHECKSUM: hashlib.sha1(content).hexdigest()}
                archive.addfile(info, io.BytesIO(content))
            else:
                if info.issym():
                    info.pax_headers = {CHECKSUM: hashlib.sha1(info.linkname.encode()).hexdigest()}
                archive.addfile(info)
    return compress(buffer.getvalue())


def pkginfo(spec, arch, size, datahash):
    apk = spec["apk"]
    fields = [
        ("pkgname", apk["package_name"]),
        ("pkgver", apk["version"]),
        ("pkgdesc", spec["description"]),
        ("url", apk["url"] or ""),
        ("builddate", str(spec["source_date_epoch"])),
        ("packager", spec["maintainer"]),
        ("size", str(size)),
        ("arch", arch["rpm"]),
        ("origin", apk["package_name"]),
        ("license", spec["license"]),
    ]
    fields += [("depend", depend) for depend in apk["depends"]]
    fields.append(("datahash", datahash))
    return "".join(f"{key} = {value}\n" for key, value in fields if value)


def build(spec, arch, tree, workdir, output, signer):
    """Write the .apk for arch from tree; unsigned when signer is None."""
    root = workdir / "apk"
    stage(tree, root)
    normalize(root, spec["source_date_epoch"])
    data = data_stream(root, spec["source_date_epoch"])
    size = sum(path.stat().st_size for path in root.rglob("*") if path.is_file() and not path.is_symlink())
    info = pkginfo(spec, arch, size, hashlib.sha256(data).hexdigest()).encode()
    control = compress(cut_tar([(member(".PKGINFO", info, spec["source_date_epoch"]), info)]))
    package = control + data
    (output / arch["files"]["apk"]).write_bytes(signer.signed(control) + data if signer else package)


def package_signature(package):
    """(key name, signature, signed control stream) of an .apk, or None when unsigned."""
    streams = gzip_streams(package)
    with tarfile.open(fileobj=io.BytesIO(streams[0][1])) as archive:
        names = archive.getnames()
        if len(streams) != 3 or len(names) != 1 or not names[0].startswith(SIGNATURE):
            return None
        signature = archive.extractfile(names[0]).read()
    return names[0].removeprefix(SIGNATURE), signature, streams[1][0]


def index_entry(package):
    """The APKINDEX lines for an .apk."""
    control = gzip_streams(package)[-2][0]
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(control))) as archive:
        text = archive.extractfile(".PKGINFO").read().decode()
    info = {}
    for line in text.splitlines():
        key, separator, value = line.partition(" = ")
        if separator:
            info.setdefault(key, []).append(value)
    one = {key: values[0] for key, values in info.items()}
    lines = [f"C:Q1{base64.b64encode(hashlib.sha1(control).digest()).decode()}"]
    for tag, key in (("P", "pkgname"), ("V", "pkgver"), ("A", "arch")):
        lines.append(f"{tag}:{one[key]}")
    lines += [f"S:{len(package)}", f"I:{one['size']}"]
    for tag, key in (("T", "pkgdesc"), ("U", "url"), ("L", "license"), ("o", "origin"), ("m", "packager"), ("t", "builddate")):
        if one.get(key):
            lines.append(f"{tag}:{one[key]}")
    if info.get("depend"):
        lines.append("D:" + " ".join(info["depend"]))
    return "\n".join(lines)


def read_index(signed):
    """Entries of a signed APKINDEX.tar.gz, each its text and fields."""
    if signed is None:
        return []
    with tarfile.open(fileobj=io.BytesIO(gzip_streams(signed)[-1][1])) as archive:
        text = archive.extractfile("APKINDEX").read().decode()
    entries = []
    for block in text.strip().split("\n\n"):
        if block.strip():
            fields = dict(line.split(":", 1) for line in block.splitlines() if ":" in line)
            entries.append((block.strip(), fields))
    return entries


def write_index(entries, description, signer):
    """An APKINDEX.tar.gz of entry texts; unsigned when signer is None."""
    index = ("\n\n".join(entries) + "\n\n").encode()
    text = (description + "\n").encode()
    archive = cut_tar([(member("DESCRIPTION", text), text), (member("APKINDEX", index), index)])
    index = compress(archive + b"\0" * 1024)
    return signer.signed(index) if signer else index


def elf_interpreter(path):
    """The ELF program interpreter of path, such as /lib64/ld-linux-x86-64.so.2, or None."""
    with path.open("rb") as file:
        header = file.read(64)
        if len(header) < 52 or header[:4] != b"\x7fELF":
            return None
        bits64, endian = header[4] == 2, "<" if header[5] == 1 else ">"
        if bits64:
            phoff, phentsize, phnum = struct.unpack_from(endian + "Q", header, 32)[0], *struct.unpack_from(endian + "HH", header, 54)
        else:
            phoff, phentsize, phnum = struct.unpack_from(endian + "I", header, 28)[0], *struct.unpack_from(endian + "HH", header, 42)
        for index in range(phnum):
            file.seek(phoff + index * phentsize)
            entry = file.read(phentsize)
            if struct.unpack_from(endian + "I", entry, 0)[0] != 3:  # PT_INTERP
                continue
            if bits64:
                offset, size = struct.unpack_from(endian + "Q", entry, 8)[0], struct.unpack_from(endian + "Q", entry, 32)[0]
            else:
                offset, size = struct.unpack_from(endian + "I", entry, 4)[0], struct.unpack_from(endian + "I", entry, 16)[0]
            file.seek(offset)
            return file.read(size).rstrip(b"\0").decode(errors="replace")
    return None


def glibc_binaries(tree):
    """Package paths below tree whose ELF loader is glibc's."""
    found = []
    for path in sorted(tree.rglob("*")):
        if path.is_file() and not path.is_symlink():
            interpreter = elf_interpreter(path)
            if interpreter and GLIBC_LOADER in interpreter:
                found.append("/" + str(path.relative_to(tree)))
    return found
