#!/usr/bin/env python3
"""Private files, kept in this public repository only as ciphertext.

The passphrase is the PRIVATE_PASSPHRASE repository secret; the same passphrase is typed once on each device that
should read the private parts. A key is derived from it with PBKDF2-SHA256 (600,000 rounds, salt in private/salt)
and used with AES-256-GCM. This script never prints private content.

  python scripts/vault.py unseal    before the jobs run: decrypt private/vault.enc into the working tree,
                                    then apply any edits waiting in private/inbox/
  python scripts/vault.py seal      before committing: encrypt the private files again, write the bundles the
                                    page reads, answer export requests, and remove every plaintext copy
  python scripts/vault.py status    which private files exist (names and sizes only)
  python scripts/vault.py addlist   what a job may commit (see below)

What counts as private is listed in private/manifest.json:
  {"files": [...],                      paths kept in the vault and never committed readable; or, to keep jobs that
                                        run at the same time apart, {"private/vault.enc": [...], "private/b.enc": [...]}
   "publish": {"private/x.enc": [...]}, bundles for the page: each is the listed files, encrypted
   "each": {"private/days/": "days/"},  every file in days/ becomes its own private/days/<name>.enc and is then
                                        dropped (for the page to read; jobs don't get these back)
   "zip": true,                         compress before encrypting (the reading device needs DecompressionStream)
   "public": [...]}                     generated files that anyone may read (a trailing / means the folder)

Without the PRIVATE_PASSPHRASE secret this script changes nothing: the listed files stay readable in the repository,
as they were before private mode existed, and `addlist` includes them. With it, `seal` moves them into the vault and
takes them out of the repository, and `addlist` names only the public files and the ciphertext.

Maintaining private files without knowing the passphrase (for whoever can push to this repository):
  write    put {"files": {"path": "new text" or null}, "merge": {"file.json": {...}}} through `vault.py pack-edit`
           to get a file for private/inbox/: it is encrypted to private/inbox.pub.pem, which only the build can open
  read     put {"pubkey": "<your RSA public key, PEM>", "paths": [...]} in private/requests/<name>.json: the
           next build writes private/exports/<name>.enc, readable only with your private key
"""
import base64
import functools
import glob
import gzip
import hashlib
import json
import os
import subprocess
import sys

DIR = "private"
VAULT = DIR + "/vault.enc"
SALT = DIR + "/salt"
MANIFEST = DIR + "/manifest.json"
INBOX_KEY = DIR + "/inbox.pub.pem"
KEY_NAME = "_maintainer_key.pem"       # the build's own private key lives inside the vault
HASHES = "_published.json"             # what each published bundle held, so unchanged ones aren't rewritten
ROUNDS = 600000                        # OWASP's current figure for PBKDF2-SHA256; done once per device, then the key is kept

b64 = lambda b: base64.b64encode(b).decode()
unb64 = lambda s: base64.b64decode(s)


def passphrase():
    return os.environ.get("PRIVATE_PASSPHRASE", "").strip() or None


@functools.lru_cache(maxsize=8)
def derive(pw, salt, rounds=ROUNDS):
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, rounds, 32)


def encrypt(text, key, salt):
    """An envelope the page can open with Web Crypto: AES-256-GCM, the 16-byte tag at the end of the data."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    iv, raw = os.urandom(12), text.encode("utf-8")
    out = {"v": 1, "kdf": "PBKDF2-SHA256", "rounds": ROUNDS, "salt": b64(salt), "iv": b64(iv)}
    if manifest().get("zip"):
        raw, out["zip"] = gzip.compress(raw, 9, mtime=0), "gzip"
    out["data"] = b64(AESGCM(key).encrypt(iv, raw, None))
    return out


def decrypt(env, pw=None, key=None):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = key or derive(pw, unb64(env["salt"]), int(env.get("rounds", ROUNDS)))
    raw = AESGCM(key).decrypt(unb64(env["iv"]), unb64(env["data"]), None)
    return (gzip.decompress(raw) if env.get("zip") == "gzip" else raw).decode("utf-8")


def hybrid_encrypt(text, public_pem):
    """For someone who holds an RSA private key: a fresh AES key wrapped with RSA-OAEP(SHA-256), the text under AES-GCM."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    pub = serialization.load_pem_public_key(public_pem.encode())
    k, iv = os.urandom(32), os.urandom(12)
    oaep = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
    return {"v": 1, "alg": "RSA-OAEP-256+A256GCM", "key": b64(pub.encrypt(k, oaep)), "iv": b64(iv),
            "data": b64(AESGCM(k).encrypt(iv, text.encode("utf-8"), None))}


def hybrid_decrypt(env, private_pem):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    priv = serialization.load_pem_private_key(private_pem.encode(), password=None)
    oaep = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
    return AESGCM(priv.decrypt(unb64(env["key"]), oaep)).decrypt(unb64(env["iv"]), unb64(env["data"]), None).decode("utf-8")


def new_keypair():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    k = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    return (k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(),
            k.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode())


def manifest():
    try:
        return json.load(open(MANIFEST, encoding="utf-8"))
    except Exception:
        return {"files": [], "publish": {}}


def vaults(m=None):
    """{vault file: [its private paths]} from the manifest (a plain list means one vault)."""
    f = (m or manifest()).get("files", [])
    return f if isinstance(f, dict) else {VAULT: f}


def existing(paths):
    """The files among paths that exist ("folder/" entries take the whole folder)."""
    out = []
    for p in paths:
        if p.endswith("/"):
            out += [f.replace(os.sep, "/") for f in glob.glob(p + "**", recursive=True) if os.path.isfile(f)]
        elif os.path.isfile(p):
            out.append(p)
    return sorted(set(out))


def private_paths(m=None):
    """Every existing file the manifest calls private."""
    m = m or manifest()
    return existing([p for paths in vaults(m).values() for p in paths] + list((m.get("each") or {}).values()))


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write(path, text):
    if os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def load_vault(pw, path=VAULT):
    if not os.path.exists(path):
        return {}
    try:
        return json.loads(decrypt(json.load(open(path, encoding="utf-8")), pw=pw))
    except Exception:
        # Stop here: sealing with a different passphrase would lock every device out and lose what is stored
        sys.exit("The PRIVATE_PASSPHRASE secret does not open %s. Nothing was changed." % path)


def merged(old, new):
    """new laid over old: objects are merged key by key, a null removes the key, anything else replaces."""
    if not isinstance(old, dict) or not isinstance(new, dict):
        return new
    out = dict(old)
    for k, v in new.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = merged(out.get(k), v)
    return out


def git(*args):
    return subprocess.run(["git"] + list(args), capture_output=True, text=True)


def unseal():
    pw = passphrase()
    if not pw:
        print("Private mode is off (no PRIVATE_PASSPHRASE secret): nothing to open.")
        return
    files = {}
    for v in vaults():
        files.update(load_vault(pw, v))
    for path, text in files.items():
        if not path.startswith("_"):
            write(path, text)
    n = 0
    for f in sorted(glob.glob(DIR + "/inbox/*.json")):   # edits left for the build, encrypted to its public key
        try:
            edit = json.loads(hybrid_decrypt(json.load(open(f, encoding="utf-8")), files[KEY_NAME]))
            for path, text in (edit.get("files") or {}).items():
                if path.startswith(("_", "/", ".git")) or ".." in path:
                    continue
                if text is None:
                    if os.path.exists(path):
                        os.remove(path)
                else:
                    write(path, text)
                n += 1
            for path, change in (edit.get("merge") or {}).items():   # add to a JSON file without replacing it
                if path.startswith(("_", "/", ".git")) or ".." in path:
                    continue
                try:
                    current = json.loads(read(path))
                except (OSError, ValueError):
                    current = {}
                write(path, json.dumps(merged(current, change), ensure_ascii=False, indent=1))
                n += 1
        except Exception as e:
            print("An inbox edit could not be applied:", type(e).__name__)
        os.remove(f)
    print("Opened %d private files; applied %d edits." % (sum(1 for p in files if not p.startswith("_")), n))


def seal():
    pw = passphrase()
    m = manifest()
    if not pw:
        print("Private mode is off (no PRIVATE_PASSPHRASE secret): nothing sealed.")
        return
    os.makedirs(DIR, exist_ok=True)
    if not os.path.exists(SALT):
        write(SALT, b64(os.urandom(16)) + "\n")
    salt = unb64(read(SALT).strip())
    key = derive(pw, salt)
    groups = vaults(m)
    main = VAULT if VAULT in groups else sorted(groups)[0]
    old = {v: load_vault(pw, v) for v in groups}
    new = {v: {p: read(p) for p in existing(paths)} for v, paths in groups.items()}
    keys = new[main]
    keys[KEY_NAME] = old[main].get(KEY_NAME) or ""
    if not keys[KEY_NAME]:
        keys[KEY_NAME], pub = new_keypair()
        write(INBOX_KEY, pub)
    files = {p: t for group in new.values() for p, t in group.items()}
    published = dict(old[main].get(HASHES) and json.loads(old[main][HASHES]) or {})
    for out, paths in (m.get("publish") or {}).items():   # the bundles the page reads
        bundle = {p: files[p] for p in paths if p in files}
        if not bundle and not os.path.exists(out):
            continue
        h = digest(bundle)
        if published.get(out) != h or not os.path.exists(out):
            write(out, json.dumps(encrypt(json.dumps(bundle, ensure_ascii=False), key, salt)))
            published[out] = h
    keys[HASHES] = json.dumps(published, sort_keys=True)
    for out, folder in (m.get("each") or {}).items():
        for p in existing([folder]):
            write(out + os.path.basename(p) + ".enc", json.dumps(encrypt(read(p), key, salt)))
    for f in sorted(glob.glob(DIR + "/requests/*.json")):   # someone with push rights asked to read some files
        name = os.path.basename(f)[:-5]
        try:
            req = json.load(open(f, encoding="utf-8"))
            want = req.get("paths") or []
            pick = {p: t for p, t in files.items() if not p.startswith("_") and ("*" in want or p in want or any(w.endswith("/") and p.startswith(w) for w in want))}
            write("%s/exports/%s.enc" % (DIR, name), json.dumps(hybrid_encrypt(json.dumps(pick, ensure_ascii=False), req["pubkey"])))
        except Exception as e:
            print("An export request could not be answered:", type(e).__name__)
        os.remove(f)
    for v in groups:   # a vault is only rewritten when what it holds has changed
        if digest(new[v]) != digest(old[v]) or not os.path.exists(v):
            write(v, json.dumps(encrypt(json.dumps(new[v], ensure_ascii=False), key, salt)))
    for p in private_paths(m):   # no readable copy may be left for `git add` to pick up
        git("rm", "--cached", "--quiet", "--ignore-unmatch", p)
        os.remove(p)
    print("Sealed %d private files into %d vault(s); %d bundles for the page." % (
        sum(1 for p in files if not p.startswith("_")), len(groups), len(m.get("publish") or {})))


def addlist():
    """What a job may commit: the public generated files and the ciphertext in private/. While private mode is off
    the readable private files are included, so everything is saved exactly as it was before private mode existed."""
    m = manifest()
    out = [p.rstrip("/") for p in m.get("public", []) if os.path.exists(p.rstrip("/"))]
    out += [DIR] if os.path.isdir(DIR) else []   # as a folder, so files removed from it are recorded too
    if not passphrase():
        out += private_paths(m)
    print("\n".join(out))


def pack_edit():
    """stdin: {"files": {path: text or null}} -> stdout: the file to save under private/inbox/<name>.json"""
    print(json.dumps(hybrid_encrypt(sys.stdin.read(), read(INBOX_KEY))))


def status():
    pw = passphrase()
    if not pw:
        print("Private mode is off (no PRIVATE_PASSPHRASE secret).")
        return
    for v in vaults():
        for p, t in sorted(load_vault(pw, v).items()):
            print("%8d  %s  (%s)" % (len(t), p, v))


if __name__ == "__main__":
    {"unseal": unseal, "seal": seal, "status": status, "pack-edit": pack_edit, "addlist": addlist}[sys.argv[1] if len(sys.argv) > 1 else "status"]()
