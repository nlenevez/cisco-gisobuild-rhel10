"""Signature-check cases for the patched gisobuild (patches/gisobuild-0388af2-rpm-sequoia-signatures.diff).

Calls gisobuild's own _pkgchecks._pkg_has_invalid_signature on real IOS-XR
packages and on tampered copies, and prints whether each result matched the
expectation stated for it.

    docker run --rm -v <patched gisobuild>:/g:ro -v <dir of XR7 .rpm files>:/repo:ro \
        -v <this dir>:/t almalinux:10 bash -c '
      dnf -q -y install python3 python3-rpm python3-pyyaml python3-packaging \
          python3-pip gnupg2 rpm-build
      pip install defusedxml        # or the wheel in ../wheels
      cd /tmp && PYTHONPATH=/g/src python3 /t/signature-cases.py <wrong-key.asc> [unsigned.rpm]'

<wrong-key.asc> is any armored key that is not Cisco's, e.g.
/etc/pki/rpm-gpg/RPM-GPG-KEY-AlmaLinux-10. Writes tampered copies to /work.
"""
import glob
import logging
import os
import pathlib
import shutil
import struct
import subprocess
import sys

from lnt.builder import _pkgchecks

logging.basicConfig(level=logging.WARNING, format="    log %(levelname)s: %(message)s")

REPO = "/repo"
WORK = pathlib.Path("/work")
WORK.mkdir(exist_ok=True)

pkg = sorted(glob.glob(REPO + "/xr-8000-core-*.rpm") or glob.glob(REPO + "/xr-*.rpm"))[0]
print("package under test:", os.path.basename(pkg), os.path.getsize(pkg), "bytes")


def main_header_bounds(path):
    data = open(path, "rb").read(1 << 26)
    n, size = struct.unpack(">II", data[104:112])
    end = 96 + 16 + 16 * n + size
    main = end + (-end % 8)
    n2, size2 = struct.unpack(">II", data[main + 8:main + 16])
    return main, main + 16 + 16 * n2 + size2


def flipped(name, offset):
    dst = WORK / name
    shutil.copy(pkg, dst)
    b = bytearray(dst.read_bytes())
    b[offset] ^= 0x01
    dst.write_bytes(bytes(b))
    return dst


def forged_header(name):
    """Change one byte of the main header, then recompute the unsigned digests in the
    signature header (SHA1 269, SHA256 273 over the main header; MD5 1004 over
    header+payload) so every digest check passes and only the signature can catch it."""
    import hashlib
    dst = WORK / name
    b = bytearray(open(pkg, "rb").read())
    n, size_ = struct.unpack(">II", b[104:112])
    store = 96 + 16 + 16 * n
    tags = {}
    for i in range(n):
        tag, typ, off, cnt = struct.unpack(">IIiI", b[112 + 16 * i:128 + 16 * i])
        tags[tag] = store + off
    m_off, m_end = main_header_bounds(pkg)
    n2 = struct.unpack(">I", b[m_off + 8:m_off + 12])[0]
    target = m_off + 16 + 16 * n2 + 40   # a byte inside the main header's data store
    b[target] ^= 0x01
    hdr = bytes(b[m_off:m_end])
    for tag, digest in ((269, hashlib.sha1(hdr).hexdigest()), (273, hashlib.sha256(hdr).hexdigest())):
        if tag in tags:
            b[tags[tag]:tags[tag] + len(digest)] = digest.encode()
    if 1004 in tags:
        b[tags[1004]:tags[1004] + 16] = hashlib.md5(bytes(b[m_off:])).digest()
    dst.write_bytes(bytes(b))
    p = subprocess.run(["rpm", "-Kv", "--nosignature", str(dst)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    print("    forged header, rpm -Kv --nosignature:", "all digests OK" if p.returncode == 0 and "BAD" not in p.stdout.decode() else "digests BAD (forgery incomplete)")
    return dst


def rpm_kv(path):
    p = subprocess.run(["rpm", "-Kv", str(path)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return p.returncode, p.stdout.decode(errors="replace")


def check(label, path, key_text, expect_pass):
    with _pkgchecks._init_rpm_db() as db_dir:
        kf = db_dir / "k.asc"
        kf.write_text(key_text)
        subprocess.run(["rpm", "--dbpath", str(db_dir), "--import", str(kf)], check=True)
        res = _pkgchecks._pkg_has_invalid_signature("PKG", {"PKG": pathlib.Path(path)}, db_dir, key_text)
    passed = res is None
    ok = passed == expect_pass
    print(f"[{'OK' if ok else 'UNEXPECTED'}] {label}: expected {'PASS' if expect_pass else 'FAIL'}, got {'PASS' if passed else 'FAIL'}")
    return ok


rel = _pkgchecks._GPG_KEY_FOR[_pkgchecks.KeyType.REL]
wrong = open(sys.argv[1]).read()
main_off, main_end = main_header_bounds(pkg)
size = os.path.getsize(pkg)
print(f"main header {main_off}-{main_end}, payload {main_end}-{size}")

rc, out = rpm_kv(pkg)
print("system rpm -Kv on genuine package: rc", rc, "| sequoia parse error:", "issues/2351" in out)

def check_all(label, key_text):
    pkgs = sorted(glob.glob(REPO + "/*.rpm"))
    with _pkgchecks._init_rpm_db() as db_dir:
        kf = db_dir / "k.asc"
        kf.write_text(key_text)
        subprocess.run(["rpm", "--dbpath", str(db_dir), "--import", str(kf)], check=True)
        bad = [p for p in pkgs if _pkgchecks._pkg_has_invalid_signature(p, {p: pathlib.Path(p)}, db_dir, key_text) is not None]
    print(f"[{'OK' if not bad else 'UNEXPECTED'}] {label}: {len(pkgs) - len(bad)}/{len(pkgs)} pass {bad[:3]}")
    return not bad


results = [
    check_all("every repo package (SMUs + k9sec), Cisco release key", rel),
    check("genuine package, Cisco release key", pkg, rel, True),
    check("header tamper (1 bit in main header)", flipped("hdr.rpm", main_off + (main_end - main_off) // 2), rel, False),
    check("forged header (1 byte changed, all digests recomputed)", forged_header("forged.rpm"), rel, False),
    check("payload tamper (1 bit mid-payload)", flipped("pay-mid.rpm", main_end + (size - main_end) // 2), rel, False),
    check("payload tamper (1 bit in last byte)", flipped("pay-last.rpm", size - 1), rel, False),
    check("wrong key (distribution signing key)", pkg, wrong, False),
]
if len(sys.argv) > 2:
    results.append(check("unsigned package", sys.argv[2], rel, False))

# gpgv missing: only meaningful where the fallback is used.
if "issues/2351" in out:
    from lnt.builder import _gpgverify
    real_which = _gpgverify.shutil.which
    _gpgverify.shutil.which = lambda name: None if name.startswith("gpgv") else real_which(name)
    try:
        results.append(check("genuine package, gpgv not installed", pkg, rel, False))
    finally:
        _gpgverify.shutil.which = real_which

print("ALL AS EXPECTED" if all(results) else "SOME UNEXPECTED")
