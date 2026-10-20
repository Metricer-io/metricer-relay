# Browser-free content agents: implementation for review

This change extends the existing Relay task pipeline. It does not read ChatGPT
projects automatically, move browser history, create agents or grant permissions.
The VPS deployment and current operator-mediated Russell test stay unchanged until
a separately reviewed deployment. No real model or image run is part of this work.

| Existing agent | role_id | output_contract | Initial lane |
|---|---|---|---|
| JP | jp | jp_copy_v1 | Social copy options, two three-line captions and hashtags |
| GaryVee | garyvee | gary_design_brief_v1 | Design brief from user-selected text; no images |
| Jame Preneur | jame-preneur | jame_story_v1 | True-incident story and three platform captions |

These new roles accept only worker=codex. The existing Codex config selects either
fake or the dedicated real CLI. Claude remains Russell-only; its reviewed one-shot
handoff is unchanged. The public integration configuration still has fake workers
only. This does not authorize an autonomous public real-Codex route.

The same opt-in, selected-file registry, role restrictions, package approval,
inspected manifest, one-job limit, sandbox, ownership checks and output validation
apply. New output schemas are included in each inspected manifest and workspace.
Russell's prompt and schema remain unchanged. No image/tool features are enabled.

## First operator exercise (offline)

Use a local non-HTTP fake config with context_root pointing to
`contexts/content-synthetic`, its own private data_dir, and worker=fake.
Do not repoint the live integration config at these fixtures yet.

For each role, select exactly `<role>.instruction.synthetic` and
`<role>.business_fact.synthetic`. Submit an explicitly opted-in synthetic task
using the role/contract above. Inspect, confirm fake backend and synthetic labels,
start using that exact manifest hash, then get_status/get_result. Fake usage
counts are synthetic. Focused tests exercise this actual isolated process flow.

The complete validated JSON stays in out/strategy.json (legacy artifact filename).
If it exceeds the configured summary limit, get_result labels the preview as
truncated and identifies that artifact; the operator retrieves the complete draft
from private artifact storage. There is no new public artifact-download tool in
this change. Do not treat a truncated preview as publication-ready copy.

## Prepare private real context without approving it

1. Tim exports current role instructions, required Hub facts, selected skill text,
   task brief and relevant recent corrections with owners, versions and approvals.
   Obtain the missing Business & Product section 6a instead of trusting the older
   project mirror. Story facts and photos stay private; no blanket Hub sync.
2. Reconcile the proposed skills under marketing/content-agents in the private
   Metricer-io/metricer-ai-skills repo with the live saved skills. Pin the reviewed
   commit; explicitly include required references. The restricted worker does not
   follow SKILL.md links or auto-load plugins, CLAUDE.md or a reference directory.
3. Write a private selection JSON with role, version, and an explicit files list.
   Each item has id, type, absolute local path, source, and optional source version.
   Permitted types: instruction, skill, business_fact and reference. Current registry
   calls factual source text business_fact, including confirmed story facts.
4. Run `python scripts/stage_content_context.py --selection <private.json> --out
   <new-private-folder>` using the Relay environment. It copies only those files,
   hashes bytes, enforces file/count/16,000-character limits, and emits a draft
   registry with every entry unreviewed. It never truncates, approves or calls a model.
5. Keep the result outside Git or under an explicitly ignored private context path.
   A draft cannot be submitted with unreviewed instructions. Review source evidence,
   stale conflicts, prompt and exact checksums before approving selected entries and
   the package through the existing operator process. This utility does not do that.
6. Prepare one real task for review. Real runs, credentials, public route enablement,
   artifact delivery and image permissions need their own scoped follow-up. Retain
   browser access until each lane's actual output has been accepted by Jame.

Selection example (not an actual fact package):

```json
{"role":"jp","version":"1-draft","files":[
 {"id":"jp.role","type":"instruction","path":"/private/context-input/jp.md","source":"Reviewed role export v1"},
 {"id":"jp.skill","type":"skill","path":"/private/context-input/SKILL.md","source":"Reviewed skills commit"},
 {"id":"facts.selected","type":"business_fact","path":"/private/context-input/facts.md","source":"Hub owner/version"},
 {"id":"brief.selected","type":"reference","path":"/private/context-input/brief.md","source":"Jame-approved task version"}
]}
```

## Content decisions requiring review

The first social format preserves the latest P1/P2 correction; it is not JP's
universal funnel-copy contract. GaryVee dimensions are fixed to the current social
format; a new format gets a new contract/version. Campaign overrides such as no
interior CTAs, no slide numbers and mascot space stay versioned task/template data.
Schemas check shape, citations and simple format constraints, not factual truth,
asset existence or verbatim equivalence to input copy. Human review still checks
those meanings. A blocked response uses empty content arrays and lists missing
inputs rather than forcing fictional filler to satisfy minimum lengths.

The intended GaryVee image route uses Codex's included image capability if available
in the dedicated VPS account. This change deliberately returns a brief only. It
neither proves CLI image availability nor adds an API key/fallback. Original fonts,
logos, photo/signature access and image artifact handling remain to be implemented.
Existing approved GHL upload/scheduling operations are untouched.
