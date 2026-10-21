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

These new roles accept only worker=codex. They currently run only with the fake Codex backend. Real runs for these three
roles are hard-blocked at inspection/start until provider-only egress is built
and validated; a backend config change cannot bypass the block. Claude serves Russell and the fake-only Gusten build role (docs/gusten-funnel-build.md); its reviewed one-shot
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
`<role>.business_fact.synthetic` for JP/GaryVee, or
`jame-preneur.personal_fact.synthetic` for Jame. Submit an explicitly opted-in synthetic task
using the role/contract above. Inspect, confirm fake backend and synthetic labels,
start using that exact manifest hash, then get_status/get_result. Fake usage
counts are synthetic. Focused tests exercise this actual isolated process flow.

The complete validated JSON stays in out/strategy.json (legacy artifact filename).
If it exceeds the configured summary limit, get_result labels the preview as
truncated and names the `get_full_draft` tool. Do not treat a truncated preview as
publication-ready copy.

`get_full_draft(job_id, offset=0)` returns the complete validated draft:
- only to the client that submitted the task (the same ownership check as get_result);
- only for a `succeeded` job;
- only the job's own `out/strategy.json`. The tool takes no path, and a symlinked file is refused;
- only while that file still matches the SHA-256 recorded when Relay validated the
  draft. A changed file is refused, never returned;
- in pages of at most 12,000 characters, with `offset`, `next_offset`, `total_chars`
  and `sha256`.

To use it, call from offset 0 and follow `next_offset` until `complete` is true. Join the
pages in order and compare the UTF-8 SHA-256 with `sha256` before using the draft.
The draft remains unapproved copy for human review.

## Prepare private real context without approving it

1. Tim exports current role instructions, required Hub facts, selected skill text,
   task brief and relevant recent corrections with owners, versions and approvals.
   Obtain the missing Business & Product section 6a instead of trusting the older
   project mirror. Story facts and photos stay private; no blanket Hub sync.
2. Preserve JP's three live saved skills and add the social adapter only after
   review. GaryVee's design-brief and Jame's story skills are proposed new installs,
   not replacements; GaryVee's live calendar skill remains separate. Pin reviewed
   skill versions and explicitly include required references. The restricted worker does not
   follow SKILL.md links or auto-load plugins, CLAUDE.md or a reference directory.
3. Write a private selection JSON with role, version, and an explicit files list.
   Each item has id, type, absolute local path, source, and optional source version.
   Permitted types: instruction, skill, business_fact, personal_fact and reference.
   Jame's confirmed incident/profile facts use personal_fact and can be scoped only
   to jame-preneur. Registry loading rejects personal_fact assigned to JP/GaryVee.
   Jame packages require personal_fact; company roles require business_fact.
   These types enforce declared scope, not automatic detection of private text;
   review every selected instruction/reference too. Never mislabel story text as
   business_fact or place profile URLs in exports.
4. Run `python scripts/stage_content_context.py --selection <private.json> --out
   <new-private-folder>` using the Relay environment. It copies only those files,
   hashes bytes, enforces file/count/16,000-character limits, and emits a draft
   registry with every entry unreviewed. It never truncates, approves or calls a model.
5. Both selection JSON and package belong outside Git. The staging utility now
   refuses destinations inside any existing Git worktree (even ignored paths),
   resolves symlink aliases, and rejects absolute paths in provenance labels.
   Copied file paths are package-relative; input source filesystem paths are not
   recorded. Use a logical Hub/skill label plus version instead.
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
format; a new format gets a new contract/version. Tim could not verify the earlier
no-slide-number/no-interior-CTA example; it is not an approved default. Obtain the
actual approved C-02 brief before applying it. Use current Hub P3 v4 layout,
marketing typography, colours and logo rules; exact template IDs are still pending.
Schemas check shape, citations and simple format constraints, not factual truth,
asset existence or verbatim equivalence to input copy. Human review still checks
those meanings. A blocked response uses empty content arrays and lists missing
inputs rather than forcing fictional filler to satisfy minimum lengths.

The intended GaryVee image route uses Codex's included image capability if available
in the dedicated VPS account. This change deliberately returns a brief only. It
neither proves CLI image availability nor adds an API key/fallback. Original fonts,
logos, photo/signature access and image artifact handling remain to be implemented.
Existing approved GHL upload/scheduling operations are untouched.

## Tim review incorporated (20 Oct)

JP's social contract now retains per-hook angle, control/adjacent/new type,
selected claim source, risk note, number classification and a first-test
recommendation, alongside two three-line captions. The live skills keep their
broader ads/funnel/email/WhatsApp/VSL scope. Ogilvy handles editorial review, Mark
test strategy/alignment and Jame external approval. The 16 Oct content-log format
is a scoped adapter addition, not a claim that the live skill files already changed.

Jame's contract requires exactly one image line when draft, the fixed hashtag
line in each caption, 4:5 art direction and HD bottom-right signature metadata.
The procedure preserves product-owner positioning, collaborator attribution,
my/team/planned/result distinctions and asking before a seven-step framework.
These fields describe required composition; no photo/signature has been rendered.
The authoritative sources are Tim's current private README/voice-profile/logs,
not the Mac-local candidate consolidation. No source bytes were supplied with
Tim's hash manifests, so their contents/hashes have not been independently matched.

Personal types and Git safeguards are implemented here; provider-only egress is
not. The hard stop prevents any of these new roles from sending private context
to a real worker in this branch. Existing Russell network policy is unchanged.
The fake integration containers remain offline under the existing deployed helper;
no production firewall or route was changed by these draft corrections.

**Provider-only egress: implemented, not deployed or enabled.** The helper supports
`EGRESS_MODE=off|log|enforce` (see `docs/review/integration-network-egress.md`): real
workers on a per-family internal network whose only exit is a pinned CONNECT proxy that
checks host, port 443, public addresses and TLS SNI. The default is `off`. The hostname
list must be confirmed in log mode with an approved real run before `enforce`. Until a
reviewed activation path requires enforce mode, the hard block above stays in place.

Owner rulings recorded 20 Oct: Jame confirms **11+ years** and approves the Sinar
font licence. Keep the original licence note/provenance unchanged. The user
reported updated Hub records; the full import manifest now supplies complete
SHA-256 values. Their format is checked, but actual source/excerpt bytes have not
been received here. Match them to the selected exports before package approval. No files on Grokbot are modified by this documentation update.

Open decisions remain: Meta-acting wording, Pro entitlements/support, setup-fee
timing, exact template approval and missing reference images. Omit disputed offer
assertions; retain cautious capability wording pending the owner's decision.
The previously approved 16,000-character ceiling remains; packages may be smaller.
Tim reports verbatim excerpt sets of 11,607 (JP), 11,985 (GaryVee) and 9,541 (Jame)
characters outside Git. Those paths are on Grokbot, not this Mac, and have not been
read, transferred or independently measured here. Recheck the entire selection,
including all role/skill/reference text, through staging and inspection.

Tim reports Sinar lacks +, %, $, and ₹. GaryVee's brief must direct those glyphs
to Inter while retaining Sinar for supported brand text, including the plus in
200+. Never remove or rewrite approved copy to work around a glyph gap. Verify
actual font assets and rendered glyphs in the later image workflow; no image is
rendered by this text-only route.

## Context budget and skill excerpts (20 Oct 2026)

**One budget.** The 16,000-character ceiling covers every selected file together: role instructions,
skills, facts, references and the task brief. Staging rejects a selection over the
limit (no truncation), and inspection blocks it again.

**Skills are task-specific excerpts, never a whole library.** Each `skill` entry in a
selection must give:
- `skill`: the logical skill name;
- `task`: the role's single task, which is `social-copy` for JP, `design-brief` for GaryVee and `personal-story` for Jame;
- `excerpt: true`;
- `excerpt_of_sha256`: the verified hash of the full source skill it was cut from.

Staging refuses:
- a full skill (`excerpt` missing or false);
- a skill for another task;
- any calendar skill for GaryVee's design brief. GaryVee's live calendar skill stays a separate, unloaded skill.

For JP, select only the hook/copy methods the task needs from the three live skills,
not JP's full library.

## Tim's file verification (20 Oct 2026)

Tim reports that all 24 source/excerpt files (6 Hub source records and 18 excerpts)
match their manifest SHA-256 values on Grokbot. The bytes are still not on this Mac:
nothing was imported, registered or approved here. When the selected excerpts are
staged, staging hashes each file again. Compare those hashes with Tim's manifest
before any package review.

## Import-manifest intake

The supplied import manifest contains 27 valid-format hashes: six Hub records,
18 excerpt files, and three per-role manifest files. Jame's five excerpt digests
agree with his earlier supplied manifest. The original licence note remains
unchanged; being listed does not mean a file was edited.

Reported directory byte totals, including headers and per-role manifests, are
14,014 (JP), 15,036 (GaryVee) and 11,388 (Jame). They are not measured character
counts of final worker selections. Keep the audit manifests as operator metadata,
not automatically selected prompt context. Count full selected excerpt files,
including their headers, plus every added role/skill/brief/reference when staging.
JP/GaryVee still need the relevant approved role/skill instructions; they are not
present in the excerpt filename lists. Register approved brand factual material
under the appropriate factual type even if its filename includes .ref.; filenames
alone do not determine source type or approval. Jame facts remain personal_fact.

No excerpt bytes were imported, package approved, provider contacted or deployment
changed by this metadata intake. Full file-content verification must happen where
the private files are available; do not infer it from matching manifest entries.
