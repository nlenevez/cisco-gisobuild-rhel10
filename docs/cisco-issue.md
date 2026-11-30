# Issue for Cisco: IOS-XR RPM signatures rejected by rpm-sequoia

Ready to file with Cisco (TAC case or a GitHub issue on
[ios-xr/gisobuild](https://github.com/ios-xr/gisobuild)). Cisco does not accept
pull requests, so the patch is attached as evidence that a gisobuild-side
workaround is safe, not as a contribution. Everything below was reproduced
2026-11-30; how is in the [README](../README.md).

Attach [`gisobuild-0388af2-rpm-sequoia-signatures.diff`](../patches/gisobuild-0388af2-rpm-sequoia-signatures.diff)
and [`signature-cases.py`](../tests/signature-cases.py). The diff applies
with `git apply` on `0388af2`.

---

**Title:** IOS-XR RPM signatures have non-minimal MPI encoding; rpm 4.19 (RHEL 10) rejects them and gisobuild cannot build XR7 GISOs

**Summary**

On AlmaLinux 10, a RHEL 10 rebuild with the same rpm 4.19.1.1 and its
rpm-sequoia OpenPGP backend, gisobuild `0388af2` (RC202508220) cannot build an
XR7 golden ISO. Every affected IOS-XR
package fails the signature check, and `rpm -q` on a package file fails with
"not an rpm package". Debian 13 (rpm 4.20.1, also rpm-sequoia) reports the
same error for the same packages.

**Root cause: the package signatures, not the host**

rpm reports:

```
Header RSA signature: BAD (package tag 268: invalid OpenPGP signature: Parsing an OpenPGP packet:
  Failed to parse Signature Packet
      because: Signature appears to be created by a non-conformant OpenPGP implementation, see <https://github.com/rpm-software-management/rpm/issues/2351>.
      because: Malformed MPI: leading bit is not set: expected bit 8 to be set in  1010101 (55))
```

The RSA header signature (RPM tag 268) declares its MPI bit length as **2048
regardless of the value**. OpenPGP (RFC 4880 §3.2, RFC 9580 §3.2) requires the
exact bit length, counted from the most significant set bit. Whenever the
signature value's first byte is below 0x80, the declared length is too large
and the encoding is invalid. On the 8000 25.4.2 packages tested (SMUs
CSCwt63208, CSCwu11359 and the k9sec RPMs):

| Signature's first byte | Packages | Declared bits | Actual bits | Parses with rpm-sequoia |
|---|---|---|---|---|
| ≥ 0x80 | 19 | 2048 | 2048 | yes |
| < 0x80 | 39 | 2048 | < 2048 (e.g. 2046) | **no** |

The signatures are otherwise valid: GnuPG (`gpgv` 2.4.5) verifies all 58 against
Cisco's release key (`cisco (IOS-XR-SW-RPM.rel)`, key ID `DA0B5A46834BC6F5`).
Older rpm (4.16 on RHEL 9, 4.18 on Ubuntu 24.04) uses a lenient parser and
accepts them, which is why this has not been seen there.

**Requested fix**

1. **Signing service:** write the exact MPI bit length (strip leading zero bits)
   when producing RSA signatures. This fixes all tools, not just gisobuild.
   Existing packages would need re-signing; the workaround below covers them
   until then.
2. **gisobuild:** until signed packages are fixed, accept them on rpm-sequoia
   hosts without weakening verification. The attached patch does this:
   - Only when `rpm -Kv` fails with this specific parse error (the
     `rpm/issues/2351` marker), it falls back. The fallback requires rpm's own
     header and payload SHA256 digests to be OK, and the RSA/SHA256 header
     signature to verify with `gpgv` against the same Cisco key gisobuild
     already uses. The signed header records the payload digest (checked: the
     payload SHA256 rpm reports is stored inside the signed main header), so
     the two checks cover the whole package.
   - Every other rpm failure is still a signature failure, as today.
   - `--nosignature` added to the two metadata-only `rpm -q` calls
     (`_coordinate.py` `rpm -ql`, used after packages are verified, and
     `_isodiff.py`), matching gisobuild's other queries. The `_isodiff.py`
     change was not exercised by these tests.
3. **Development key (secondary):** RHEL 10's rpm refuses to import the DEV key
   in `_pkgchecks.py` (`Policy rejects 747278115C06976B: No binding signature
   at time …`). The release key imports fine. Not investigated further.

**Evidence the workaround is safe**

`signature-cases.py` calls gisobuild's `_pkg_has_invalid_signature` directly.
Each case's expected result was set before running it, and all matched on
AlmaLinux 10 (rpm 4.19.1.1, the fallback path) and Ubuntu 24.04 (rpm 4.18.2,
the unchanged path):

| Case | Expected | AlmaLinux 10 | Ubuntu 24.04 |
|---|---|---|---|
| All 58 genuine packages, release key | pass | 58/58 pass | 58/58 pass |
| 1 bit flipped in main header | fail | fail | fail |
| Main header byte changed, header SHA1/SHA256 and MD5 digests recomputed (digests all OK) | fail | fail (`gpgv: BAD signature`) | fail |
| 1 bit flipped mid-payload | fail | fail (Payload SHA256 BAD) | fail |
| 1 bit flipped in the last byte | fail | fail | fail |
| Wrong key (distribution signing key) | fail | fail | fail |
| Unsigned package | fail | fail | fail |
| `gpgv` not installed | fail | fail (logged) | n/a |

Full XR7 builds on AlmaLinux 10 (BaseOS + AppStream), 8000-x64-25.4.2.iso +
CSCwt63208 + CSCwu11359 + `--pkglist xr-k9sec`:

| gisobuild | Repo | Result |
|---|---|---|
| unpatched | genuine | **fails**: signature failures |
| patched | genuine | builds; 2,952 signature checks, 1,916 via the gpgv fallback, 0 failures |
| patched | one payload bit flipped in `xr-k9sec-25.4.2v1.0.0-1` | **fails**: that package listed under "Signature verification failures" (and the dependency check reports `Payload SHA256 ALT digest: BAD`) |

The eXR engine (ASR 9000) is unaffected: asr9k package signatures parse.

**Note:** the fallback needs `gpgv` (package `gnupg2`), which minimal RHEL 10
installs may lack. Without it, affected packages fail as before (safe), with
"gpgv not found" in the log.

**Not covered here:** RHEL 10 hosts also lack `genisoimage` (`isoinfo`/`mkisofs`), and
createrepo_c 1.x writes zstd metadata that the ISO's `tools/image.py` does not
read. Those are separate issues.
