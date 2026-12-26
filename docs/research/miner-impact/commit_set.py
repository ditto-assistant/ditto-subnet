#!/usr/bin/env python3
"""Commit to a private test set before a run, then prove single items later.

commit SET.jsonl SECRETS.json   print the public commitment, write the private salts
open SET.jsonl SECRETS.json ID  print one item and its proof; publishing it retires it
verify COMMITMENT.json OPENING.json

Each leaf is HMAC-SHA256(random 32-byte salt, canonical item). Without the salt, a
leaf cannot be tested against guessed questions, so the leaves reveal only the count.
"""

import argparse
import hashlib
import hmac
import json
import os
import secrets


def canonical(item):
    return json.dumps(
        item, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()


def leaf(salt, item):
    return hmac.new(bytes.fromhex(salt), canonical(item), hashlib.sha256).digest()


def node(left, right):
    return hashlib.sha256(b"\x01" + left + right).digest()


def levels(leaves):
    if not leaves:
        raise ValueError("cannot commit to an empty set")
    rows = [[hashlib.sha256(b"\x00" + x).digest() for x in leaves]]
    while len(rows[-1]) > 1:
        row = rows[-1]
        # An odd last node moves up as is; duplicating it lets two sets share a root.
        rows.append(
            [
                node(*row[i : i + 2]) if i + 1 < len(row) else row[i]
                for i in range(0, len(row), 2)
            ]
        )
    return rows


def read_set(path):
    with open(path) as f:
        items = [json.loads(line) for line in f if line.strip()]
    ids = [x["id"] for x in items]
    if len(set(ids)) != len(ids):
        raise ValueError("item ids must be unique")
    return items


def commit(items, salts):
    rows = levels([leaf(salts[x["id"]], x) for x in items])
    return {
        "scheme": "hmac-sha256-merkle-v1",
        "items": len(items),
        "root": rows[-1][0].hex(),
    }


def opening(items, salts, item_id):
    index = next(i for i, x in enumerate(items) if x["id"] == item_id)
    path, at = [], index
    for row in levels([leaf(salts[x["id"]], x) for x in items])[:-1]:
        sibling = at ^ 1
        if sibling < len(row):
            path.append(
                {
                    "side": "right" if sibling > at else "left",
                    "hash": row[sibling].hex(),
                }
            )
        at //= 2
    return {"item": items[index], "salt": salts[item_id], "path": path}


def verify(commitment, proof):
    at = hashlib.sha256(b"\x00" + leaf(proof["salt"], proof["item"])).digest()
    for step in proof["path"]:
        other = bytes.fromhex(step["hash"])
        at = node(at, other) if step["side"] == "right" else node(other, at)
    return hmac.compare_digest(at.hex(), commitment["root"])


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("action", choices=("commit", "open", "verify"))
    p.add_argument("args", nargs="+")
    a = p.parse_args()
    if a.action == "verify":
        with open(a.args[0]) as c, open(a.args[1]) as o:
            ok = verify(json.load(c), json.load(o))
        print("valid" if ok else "INVALID")
        raise SystemExit(not ok)
    items = read_set(a.args[0])
    if a.action == "commit":
        salts = {x["id"]: secrets.token_hex(32) for x in items}
        # O_EXCL: without its salts, an earlier commitment can never be opened.
        with os.fdopen(
            os.open(a.args[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as f:
            json.dump(salts, f)
        print(json.dumps(commit(items, salts)))
        return
    with open(a.args[1]) as f:
        print(json.dumps(opening(items, json.load(f), a.args[2]), ensure_ascii=False))


if __name__ == "__main__":
    main()
