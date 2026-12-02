# cisco-gisobuild-rhel10

Run Cisco's IOS-XR golden ISO builder, [gisobuild](https://github.com/ios-xr/gisobuild),
on RHEL 10 with only BaseOS and AppStream (no EPEL).

Reference for [github.com/ios-xr/gisobuild](https://github.com/ios-xr/gisobuild)
at commit `0388af2` (2025-09-22, `RC202508220`), on RHEL 10 with only the BaseOS
and AppStream repositories. Verified 2026-11-26 and 2026-11-30 in AlmaLinux 10 containers
(BaseOS + AppStream only, CRB/EPEL off), which carry the same packages:
rpm 4.19.1.1, Python 3.12, createrepo_c 1.1.2, xorriso 1.5.6, gnupg2 2.4.5.

Contents:

- `gisobuild-rhel10`: launcher; puts `bin/` first on `PATH` and runs `$GISOBUILD/src/gisobuild.py` (default `/opt/gisobuild`)
- `bin/isoinfo`: genisoimage-compatible `isoinfo` (`-d -f -l -x -R`)
- `bin/rpm`: rpm wrapper for Cisco's signatures under rpm-sequoia (rpm#2351)
- `bin/createrepo_c`: forces gzip metadata
- `lib/pkglist_check.py`: run by the launcher; warns about `--pkglist` entries that would add nothing (XR7)
- `wheels/`: `defusedxml` 0.7.1 for offline installs
- `patches/gisobuild-0388af2-rpm-sequoia-signatures.diff`: alternative to `bin/rpm`: the same signature check inside gisobuild
- `tests/signature-cases.py`: genuine, tampered, forged, wrong-key and unsigned package cases against the patched check
- `docs/cisco-issue.md`: the issue for Cisco to fix their package signing

## What breaks, and why

Stock gisobuild does not run on a plain RHEL 10 host. Four separate problems:

| Problem | Effect | Fix in the kit |
|---|---|---|
| **No `isoinfo`/`mkisofs`.** gisobuild needs both from `genisoimage`, which RHEL 9 and 10 dropped (it is EPEL only). | Requirements check fails; every ISO read fails. | `bin/isoinfo`: a small pure-Python replacement. `mkisofs` comes from RHEL's own `xorriso` package. |
| **rpm 4.19 + Sequoia refuses Cisco's signatures.** Cisco's XR RPMs carry OpenPGP signatures with a non-conformant MPI encoding; rpm-sequoia will not even parse them ("Malformed MPI: leading bit is not set", [rpm#2351](https://github.com/rpm-software-management/rpm/issues/2351)). Same as Debian 13. | XR7: every package fails the signature check ("not signed with the same key as the base ISO"), and a plain `rpm -q` of a package file fails with "not an rpm package". eXR (asr9k) packages are not affected: their signatures parse. | `bin/rpm`: a wrapper used only by gisobuild (see below). |
| **createrepo_c 1.x writes zstd metadata.** The ISO's own `tools/image.py` copies `repodata/primary.xml.gz`; RHEL 10's createrepo_c writes `primary.xml.zst`. | XR7 build fails at the very end: `MetadataCopyError ... primary.xml.gz`. | `bin/createrepo_c`: adds `--general-compress-type=gz`. |
| **`python3-defusedxml` is EPEL only.** | XR7 engine and `isols.py` stop at import. | Install the wheel from `wheels/` (or PyPI). |

Two smaller ones, fixed by packages: the ISO's `image.py` calls `isosize`
(`util-linux`, not in minimal installs), and `import distutils` needs
`python3-setuptools` on Python 3.12.

### The rpm wrapper

The wrapper only changes behaviour gisobuild depends on; everything else is passed
to `/usr/bin/rpm` unchanged.

- **Queries** (`-q…`) get `--nosignature`. They only read metadata; rpm still
  checks the digests.
- **`-K` / `--checksig`** runs the real rpm first. Only when that fails with the
  rpm#2351 parse error does the wrapper fall back, and then it passes only if:
  - rpm's own digest checks (`-Kv --nosignature`) all report `OK`, and
  - `gpgv` verifies the package's RSA header signature (tag 268) against the
    keys gisobuild imported into the same `--dbpath`, with `VALIDSIG` showing
    RSA and SHA256.

  Its output then matches rpm's (`Header V4 RSA/SHA256 Signature, key ID …: OK`),
  which is what gisobuild looks for. Any other failure is returned as rpm
  reported it.

GnuPG accepts the same signature bytes Sequoia rejects. Tested on real 8000
25.4.2 packages: Cisco's release key verifies them; the development key gives
"No public key"; one flipped header byte gives "BAD signature" (and rpm's own
digests fail).

The kit's `bin/` is put first on `PATH` by the `gisobuild-rhel10` launcher only.
Nothing is installed over system tools, and `rpm`, `isoinfo` and `createrepo_c`
behave normally for everything else on the host.

### Alternative: patch gisobuild instead of using the rpm wrapper

[`patches/gisobuild-0388af2-rpm-sequoia-signatures.diff`](patches/gisobuild-0388af2-rpm-sequoia-signatures.diff) moves the signature
fallback into gisobuild itself (`git apply` on `0388af2`). With it applied,
drop `bin/rpm` from the kit; `isoinfo` and `createrepo_c` are still needed.

- `_pkgchecks.py`: only when `rpm -Kv` fails with the rpm#2351 parse error,
  require rpm's header and payload SHA256 digests to be OK, and verify the
  RSA/SHA256 header signature with `gpgv` against the key gisobuild already
  uses (new `_gpgverify.py`). Any other rpm failure is a signature failure,
  as before.
- `_coordinate.py` (`rpm -ql`, run after packages are verified) and
  `_isodiff.py`: `--nosignature`, like gisobuild's other queries.

Why the signatures fail: Cisco's signing tool always records the RSA
signature as 2048 bits long. When the value's first byte is below 0x80 the
true length is shorter, and rpm-sequoia rejects the inaccurate length. 39 of
the 58 8000 25.4.2 packages tested are affected; the other 19 parse normally.

Tested 2026-11-30 with [`tests/signature-cases.py`](tests/signature-cases.py),
which calls gisobuild's own check. Every case matched its stated expectation
on AlmaLinux 10 (fallback path) and Ubuntu 24.04 (unchanged path):

- all 58 genuine packages pass;
- these fail:
  - a flipped header bit;
  - a header changed with every digest recomputed (only the signature catches
    it: `gpgv: BAD signature`);
  - a flipped payload bit, mid-file or in the last byte;
  - a wrong key;
  - an unsigned package;
  - `gpgv` missing.

Full XR7 builds on AlmaLinux 10 with the patch and no `bin/rpm`:

| gisobuild | Result |
|---|---|
| Unpatched (control) | Fails on signatures. |
| Patched | Builds; 2,952 checks, 1,916 via gpgv, 0 failures. |
| Patched, one k9sec payload bit flipped | Fails and names the package. |

The fallback needs `gpgv` (`dnf install gnupg2`, already in the install list
above). `check_requirements.py` does not check for it; without it, affected
packages fail safely with "gpgv not found" in the log. The patch does not fix
the development-key import problem listed under "Not tested".

Cisco does not take pull requests. The draft issue asking them to fix the
signing (and, until then, gisobuild) is
[docs/cisco-issue.md](docs/cisco-issue.md).

### Optional packages: the `--pkglist` check

For XR7 ISOs (8000, NCS 540L, NCS 5700, …), gisobuild adds an optional package
that is not already in the base ISO only when a `--pkglist` entry matches it. An
entry is one of:

- an exact `.rpm` filename; or
- a regex searched against the package's base name. For
  `xr-k9sec-25.4.2v1.0.0-1.x86_64.rpm` the base name is `xr-k9sec`, with no
  version and no dots.

How gisobuild treats a bad entry:

- **It matches nothing** (a typo, a bundle name, `xr-cdp-pid`): gisobuild adds
  nothing for it and **says nothing**. The build succeeds without the package.
- **It contains a dot but doesn't end in `.rpm`**
  (`xr-k9sec-25.4.2v1.0.0-1`): gisobuild refuses it and stops.

The launcher checks every entry against the packages gisobuild will read from
`--repo`, then starts gisobuild unchanged. It reads `--repo` the way gisobuild
does: every `.rpm` under each folder, plus the RPMs inside `.tar` / `.tgz`
archives at the top of each folder. It warns about any entry that will add
nothing, and suggests the base name when it can:

```text
WARNING (gisobuild-rhel10): these --pkglist entries will not add any package:
  xr-k9sec-25.4.2v1.0.0-1: gisobuild refuses a name containing '.' and stops; did you mean '^xr-k9sec$'?
  xr-cdp-pid: matches no package name in --repo, so gisobuild silently adds nothing for it; did you mean '^xr-cdp$'?
```

Anchor names (`'^xr-k9sec$'`) so a short name doesn't also catch longer ones.
`--yamlfile` input is checked too. eXR ISOs are not checked: that engine lists
skipped packages itself. The check only warns. It never changes what gisobuild
is given or stops a build.

### The isoinfo replacement

Reads ISO 9660 + Rock Ridge directly and implements what gisobuild uses: `-d`,
`-f`, `-l`, `-x`, with or without `-R`. The output is byte-identical to
genisoimage's `isoinfo` (same breadth-first order, real extents and flags, dates,
trailing spaces, symlink targets, the El Torito boot catalog block in `-d`).
Joliet is not read (`-J` is accepted and ignored); gisobuild does not use it. The eXR engine depends on this: it parses `-l` by field position
and `dd`s the initrd out of nested ISOs using the extent column.

## Install

As root:

```sh
dnf install -y python3 python3-rpm python3-pyyaml python3-packaging python3-setuptools \
    python3-pip rpm cpio gzip createrepo_c file xorriso squashfs-tools openssl zip unzip \
    libcdio gnupg2 util-linux git

git clone https://github.com/nlenevez/cisco-gisobuild-rhel10 /opt/gisobuild-rhel10

# defusedxml: the wheel is in the kit (sha256 a352e7e4…f6198a61); or omit --no-index to use PyPI
python3 -m pip install --no-index /opt/gisobuild-rhel10/wheels/defusedxml-0.7.1-py2.py3-none-any.whl

git clone https://github.com/ios-xr/gisobuild /opt/gisobuild
git -C /opt/gisobuild checkout 0388af2
PATH=/opt/gisobuild-rhel10/bin:$PATH python3 /opt/gisobuild/src/lnt/check_requirements.py
```

`check_requirements.py` prints nothing and exits 0 when all is well.
Set `GISOBUILD=/path/to/gisobuild` if it is not in `/opt/gisobuild`.

### Offline hosts

A host without EPEL may not reach GitHub either. On a
connected machine, bundle both and carry the tarball over:

```sh
git -C gisobuild archive --prefix=gisobuild/ 0388af2 > gisobuild-0388af2.tar
git -C cisco-gisobuild-rhel10 archive --prefix=gisobuild-rhel10/ HEAD > gisobuild-rhel10.tar
```

Unpack both under `/opt`; the `pip install --no-index` line above needs nothing
else from the network.

**Alternative to the `isoinfo` replacement:** if carried-in RPM files are allowed,
EPEL 10's `genisoimage` RPM installed as a local file (`dnf install
./genisoimage-*.rpm`) provides the real `isoinfo`; drop `bin/isoinfo` from the
kit. The rpm and createrepo_c wrappers are still needed.

## Use

Run the launcher instead of `gisobuild.py`; arguments are unchanged.

```sh
cd /scratch && TMPDIR=/scratch \
  /opt/gisobuild-rhel10/gisobuild-rhel10 --clean \
    --iso 8000-x64-25.4.2.iso --repo ./rpms --pkglist xr-k9sec \
    --label smu1 --out-directory ./out
```

- **Run as root.** eXR (ASR 9000, NCS 5500 …) needs it: it loop-mounts the ISO
  and chroots. XR7 can run unprivileged through `unshare -r rpm`, but that path
  was not tested with the kit. Under `sudo` the launcher sets `PATH` itself, so `secure_path`
  should not drop the kit (reasoned, not tested: the tests ran as root).
- Give it ~20 GB free in `TMPDIR` and the output directory: the eXR engine
  refuses to start under 17 GB.
- The repo directory must be **writable** for eXR: it `chmod`s every RPM before
  reading it, and with a read-only repo it silently finds "0 Cisco RPMs".
- `--out-directory` must not be a mount point: `--clean` deletes and recreates it.
- To check an XR7 result:
  `PATH=/opt/gisobuild-rhel10/bin:$PATH python3 /opt/gisobuild/src/lntmod/isols.py -i <giso> --fixes`.

## How it was verified

Same inputs on AlmaLinux 10 (kit) and on Ubuntu 24.04 (real genisoimage, rpm 4.18),
then the outputs were compared:

| Build | Inputs | Result |
|---|---|---|
| XR7, 8000 | `8000-x64-25.4.2.iso`, SMUs CSCwt63208 + CSCwu11359, `xr-k9sec` | Built in 2 min. 2,952 signature checks, 0 failures. `isols --fixes`, `--rpms`, ISO file list and El Torito report identical to the Ubuntu build. |
| eXR, ASR 9000 | `asr9k-mini-x64-25.4.2.iso`, SMUs CSCws82242 (XR) + CSCws98764 (sysadmin) | Built. File list and El Torito report identical; `giso_info.txt` differs only in build time and host. |

`isoinfo` (every mode, with and without `-R`) was byte-identical to genisoimage
on the base 8000 ISO, on the built golden ISO, and on two synthetic ISOs (one made
by genisoimage, one by `xorriso -as mkisofs`) with an El Torito boot image, a
symlink, a 150-character name and nested directories. `-x` extractions matched
by sha256, and a missing path gives empty output with rc 0, as genisoimage does.

The rpm wrapper was also checked against a key rpm-sequoia does import (the
distribution's own signing key): a Cisco package fails with rc 1.

## Not tested

- Booting the AlmaLinux-built golden ISOs on hardware (they match the Ubuntu-built
  ones, which is the evidence).
- SELinux enforcing for the eXR loop mounts and chroot (containers have none),
  and the host kernel's loop and ISO 9660 support: the eXR test used the
  test host's Ubuntu kernel. Check both on the real host first.
- eXR platforms that nest ISOs (`ncs5500`, `ncs560`, `ncs540`, `iosxrwbd`)
  extract the initrd with `isoinfo -l` extents and `dd`. The extents are
  byte-identical to genisoimage's, but no nested-platform build was run.
- XR7 as a non-root user (`unshare -r`).
- FIPS mode.
- Development-signed (DEV key) images: RHEL 10's rpm refuses to import Cisco's
  DEV key ("No binding signature"), so a DEV-signed XR7 build would fail at key
  import. Release images use the REL key, which imports fine.
- `--docker` mode (it builds its own container and does not use the kit).

## License

BSD 3-Clause; see [LICENSE](LICENSE).
[`patches/gisobuild-0388af2-rpm-sequoia-signatures.diff`](patches/gisobuild-0388af2-rpm-sequoia-signatures.diff)
modifies Cisco's gisobuild, which is under its own BSD 3-Clause license
(Copyright Cisco Systems, Inc. and its affiliates). `wheels/` contains
[defusedxml](https://github.com/tiran/defusedxml) 0.7.1, under the Python Software
Foundation License.
