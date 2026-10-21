"""Stage explicit selected files as a PRIVATE, unapproved context package. Never run a worker.

Usage: python scripts/stage_content_context.py --selection /private/selection.json --out /private/context
Selection: {"role":"jp", "version":"1-draft", "files":[
 {"id":"jp.role", "type":"instruction", "path":"/absolute/role.md", "source":"Hub version/date"},
 {"id":"facts.selected", "type":"business_fact", "path":"/absolute/facts.md", "source":"Hub version/date"}]}
Skill entries are task-specific excerpts only and must also name their skill, the role's task and
the SHA-256 of the full source they were cut from:
 {"id":"jp.skill.hooks", "type":"skill", "path":"/absolute/excerpt.md", "source":"Hub skill v3",
  "skill":"JP Hook and Headline Rotation", "task":"social-copy", "excerpt":true, "excerpt_of_sha256":"<64 hex>"}
Gusten (role "gusten", funnel-build skill excerpts) also needs at least one "reference" file: the
approved Russell structure and/or JP copy it builds from. Gusten runs on the Claude worker only.
No globbing, recursive discovery, approval or truncation. All selected text, skills included, counts toward 16k.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path

from metricer_relay.content import BUILD_ROLE_CONTRACTS, EXCLUDED_SKILL_WORDS, ROLE_CONTRACTS, ROLE_SKILL_TASKS
from metricer_relay.config import Limits
from metricer_relay.registry import ID_RE, load_registry


def check_skill_excerpt(role: str, entry: dict) -> None:
    """A skill file must be a task-specific excerpt for this role's task, never a whole skill or library."""
    name, task = entry.get("skill"), entry.get("task")
    if not isinstance(name, str) or not name.strip() or len(name) > 120 or any(c in name for c in "\n\r\x00"):
        raise ValueError("skill entries must name their skill (a short logical label)")
    if entry.get("excerpt") is not True:
        raise ValueError(f"{entry['id']}: select a task-specific skill excerpt, not a full skill or library")
    if task != ROLE_SKILL_TASKS[role]:
        raise ValueError(f"{entry['id']}: skill excerpt task must be {ROLE_SKILL_TASKS[role]!r} for role {role}")
    if any(w in name.lower() for w in EXCLUDED_SKILL_WORDS.get(role, ())):
        raise ValueError(f"{entry['id']}: {name!r} is not used for {ROLE_SKILL_TASKS[role]} work")
    digest = entry.get("excerpt_of_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError(f"{entry['id']}: give excerpt_of_sha256, the verified hash of the full source skill")


def stage(selection: dict, destination: Path) -> dict:
    role = selection['role']
    contracts = {**ROLE_CONTRACTS, **BUILD_ROLE_CONTRACTS}
    if role not in contracts:
        raise ValueError('unsupported content role')
    # Resolve before inspecting ancestors: symlink aliases must not bypass this rule.
    destination = destination.expanduser().resolve()
    for parent in (destination, *destination.parents):
        if (parent / ".git").exists() or all((parent / x).exists() for x in ("HEAD", "objects", "refs")):
            raise ValueError("private context must be staged outside Git repositories, including ignored paths")
    entries = selection['files']
    if not 1 <= len(entries) <= 20:
        raise ValueError('select 1-20 explicit files')
    if destination.exists():
        raise ValueError('destination already exists; never overwrite a context package')
    staged = []
    seen = set()
    for entry in entries:
        cid, typ = entry['id'], entry['type']
        if not isinstance(cid, str) or not ID_RE.fullmatch(cid) or cid in seen:
            raise ValueError('invalid or duplicate context id')
        seen.add(cid)
        if typ not in ('instruction', 'skill', 'business_fact', 'personal_fact', 'reference'):
            raise ValueError('unsupported context type')
        if typ == "personal_fact" and role != "jame-preneur":
            raise ValueError("personal facts cannot be staged for JP or GaryVee")
        if typ == "skill":
            check_skill_excerpt(role, entry)
        source = entry['source']
        if not isinstance(source, str) or not source.strip() or len(source) > 300 or any(c in source for c in "\n\r\x00"):
            raise ValueError("source must be a short logical provenance label")
        if re.search(r"(^|\s)(/|~/|[A-Za-z]:[\\/]|file://)", source):
            raise ValueError("source must use a logical Hub/skill reference, not an absolute filesystem path")
        p = Path(entry['path'])
        if not p.is_absolute() or not p.is_file() or p.is_symlink():
            raise ValueError('use explicit absolute regular source files, not symlinks')
        with p.open('rb') as f:
            raw = f.read(Limits().max_file_bytes + 1)
        if len(raw) > Limits().max_file_bytes:
            raise ValueError('selected file exceeds per-file limit')
        text = raw.decode('utf-8')
        if not text.strip() or '\0' in text:
            raise ValueError('source must be nonempty UTF-8 text')
        staged.append((entry, raw, len(text)))
    chars = sum(s[2] for s in staged)
    if chars > Limits().max_context_chars:
        raise ValueError(f'selected context is {chars} characters; limit is {Limits().max_context_chars}; select smaller references, no automatic truncation')
    fact_type = 'personal_fact' if role == 'jame-preneur' else 'business_fact'
    if not any(e['type'] in ('instruction', 'skill') for e, _, _ in staged) or not any(e['type'] == fact_type for e, _, _ in staged):
        raise ValueError(f'select a role instruction/skill and {fact_type} sources for review')
    if role in BUILD_ROLE_CONTRACTS and not any(e['type'] == 'reference' for e, _, _ in staged):
        raise ValueError('select the approved Russell structure and JP copy as reference sources for a Gusten build')
    version = str(selection['version'])
    # Write privately and publish the complete draft atomically within its parent.
    destination.parent.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix='.content-draft-', dir=destination.parent))
    try:
        q = lambda v: json.dumps(v, ensure_ascii=False)
        registry = f'[package]\nid = {q(role + "-context")}\nversion = {q(version)}\nsynthetic = false\nstatus = "draft"\n'
        for i, (e, raw, _) in enumerate(staged):
            name = f'{i+1:02d}.md'; (scratch/name).write_bytes(raw); (scratch/name).chmod(0o600)
            registry += '\n[[context]]\n' + f'id = {q(e["id"])}\npath = {q(name)}\ntype = {q(e["type"])}\nroles = [{q(role)}]\nsource = {q(e["source"])}\nversion = {q(str(e.get("version", version)))}\nsha256 = {q(hashlib.sha256(raw).hexdigest())}\napproval = "unreviewed"\n'
        (scratch/'registry.toml').write_text(registry)
        (scratch/'registry.toml').chmod(0o600)
        load_registry(scratch)  # Validate the registry without approving or loading instructions.
        scratch.rename(destination)
    except BaseException:
        shutil.rmtree(scratch)
        raise
    skills = [{'id': e['id'], 'skill': e['skill'], 'task': e['task'], 'excerpt_of_sha256': e['excerpt_of_sha256'], 'chars': n}
              for e, _, n in staged if e['type'] == 'skill']
    return {'role':role, 'output_contract':contracts[role], 'worker':'claude' if role in BUILD_ROLE_CONTRACTS else 'codex',
            'context_ids':list(e['id'] for e,_,_ in staged), 'context_chars':chars,
            'skill_excerpts': skills, 'status':'draft', 'runnable':False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--selection', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    args = p.parse_args()
    try:
        result = stage(json.loads(args.selection.read_text()), args.out)
    except (KeyError, ValueError, OSError) as exc:
        p.exit(1, f'Cannot stage draft: {exc}\n')
    print(json.dumps(result, indent=2))

if __name__ == '__main__':
    main()
