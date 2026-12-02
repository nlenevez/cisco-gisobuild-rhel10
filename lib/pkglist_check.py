"""Warn about --pkglist entries that gisobuild's XR7 engine will silently ignore.

For an XR7 (LNT) ISO, gisobuild adds an optional package that is not in the
base ISO only when a --pkglist entry matches it (lnt/builder/_pkgpicker.py):

  - an entry ending in ".rpm" must equal the filename of one of the packages;
  - any other entry is a regex, re.search()ed against the package's base name
    (xr-k9sec for xr-k9sec-25.4.2v1.0.0-1.x86_64.rpm), never its version or
    its per-PID instance names.

An entry that matches nothing is dropped without a word. (An entry with a
"." that does not end in ".rpm" is refused outright by gisobuild, which then
stops; this script names the base name it was probably meant to be.) This script finds the
packages gisobuild will see in --repo the way gisobuild does (every .rpm under
each folder, recursively, plus the .rpm files inside .tar/.tgz/.tar.gz archives
at the top of each folder, or given directly) and prints a warning for each
entry that matches none of them. It only warns: gisobuild runs either way.
eXR ISOs are skipped (that engine reports skipped packages itself).
"""
import argparse
import glob
import os
import re
import subprocess
import sys
import tarfile

INSTANCE = re.compile(r'-(?:pid-)?[0-9a-f]{16}$')
ARCHIVES = ('.tar', '.tgz', '.tar.gz')


def args_from(argv):
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument('--iso')
    p.add_argument('--repo', nargs='+', default=[])
    p.add_argument('--pkglist', nargs='+', default=[])
    p.add_argument('--yamlfile')
    a, _ = p.parse_known_args(argv)
    if a.yamlfile:
        try:
            import yaml
            y = (yaml.safe_load(open(a.yamlfile)) or {}).get('packages') or {}
        except Exception:
            y = {}
        a.iso = a.iso or y.get('iso')
        a.repo = a.repo or list(y.get('repo') or [])
        a.pkglist = a.pkglist or list(y.get('pkglist') or [])
    return a


def is_xr7(iso):
    try:
        out = subprocess.run(['isoinfo', '-R', '-f', '-i', iso], capture_output=True, text=True, timeout=300).stdout
    except Exception:
        return None
    if '/mdata/mdata.json' in out.splitlines():
        return True
    return False if out else None


def rpm_files(repos):
    """Basenames of every .rpm gisobuild will read from the --repo arguments."""
    names = set()

    def from_archive(path):
        try:
            with tarfile.open(path) as t:
                names.update(os.path.basename(m.name) for m in t if m.isfile() and m.name.endswith('.rpm'))
        except Exception:
            pass

    for r in repos:
        if os.path.isdir(r):
            names.update(os.path.basename(f) for f in glob.glob(os.path.join(r, '**', '*.rpm'), recursive=True))
            for item in os.listdir(r):
                if item.endswith(ARCHIVES) and os.path.isfile(os.path.join(r, item)):
                    from_archive(os.path.join(r, item))
        elif r.endswith('.rpm'):
            names.add(os.path.basename(r))
        elif r.endswith(ARCHIVES):
            from_archive(r)
    return names


def base_name(filename):
    """xr-bgp-25.4.2v1.0.1-1.x86_64.rpm -> xr-bgp (name-version-release.arch.rpm)."""
    parts = filename[:-4].rsplit('-', 2)
    return parts[0] if len(parts) == 3 else filename[:-4]


def main(argv):
    a = args_from(argv)
    if not a.pkglist or not a.iso or not a.repo:
        return
    if is_xr7(a.iso) is not True:
        return
    files = rpm_files(a.repo)
    names = {base_name(f) for f in files}
    tops = {n for n in names if not INSTANCE.search(n)}
    bad = []
    for entry in a.pkglist:
        if entry.endswith('.rpm'):
            if entry not in files:
                bad.append((entry, 'no package in --repo has that exact filename'))
            continue
        hint = sorted(n for n in tops if entry.startswith(n + '-'))
        guess = f"; did you mean '^{hint[-1]}$'?" if hint else ''
        if '.' in entry:
            bad.append((entry, "gisobuild refuses a name containing '.' and stops" + guess))
            continue
        try:
            rx = re.compile(entry)
        except re.error as e:
            bad.append((entry, f'not a valid regular expression ({e})'))
            continue
        if not any(rx.search(n) for n in tops):
            bad.append((entry, 'matches no package name in --repo, so gisobuild silently adds nothing for it' + guess))
    if not bad:
        return
    w = sys.stderr.write
    w('\nWARNING (gisobuild-rhel10): these --pkglist entries will not add any package:\n')
    for entry, why in bad:
        w(f'  {entry}: {why}\n')
    w('An entry is either an exact .rpm filename, or a regex matched against the package\'s base\n'
      'name with no version and no dots (xr-k9sec, not xr-k9sec-25.4.2v1.0.0-1). Packages already\n'
      'in the base ISO need no entry.\n\n')


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except Exception:
        pass
