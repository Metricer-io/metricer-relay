# Labelled three-step layout (`p3-labelled-steps`)

This is a review candidate, not an approved template and not evidence that the integrated
Grok Bot workflow passed. Draft only: nothing was published, scheduled, uploaded, or sent to GHL.

## What changed

- **Gary contract (`gary_design_brief_v1`)**: each `DesignSlide` gains `layout`
  (`p3-header` | `p3-labelled-steps`) and `diagram` (`label` plus exactly three ordered `steps`, each
  1 to 40 characters).
  - `p3-labelled-steps` requires a diagram, and `p3-header` must have none.
  - The structured-output schema lists every field as required and carries no defaults.
  - Stored briefs without the fields still validate as `p3-header`.
- **Frozen manifest**:
  - For labelled slides, the request carries `layout` and `diagram`, so the manifest hash covers every
    rendered word. `selected_text` reports `workflow_label` and `steps`, and delivery re-checks them.
  - Existing (`p3-header`) briefs freeze the same five-field slide and the same three-key
    `selected_text` as before.
- **Renderer**: `render()` picks a layout explicitly. Unknown layouts, or a layout that disagrees with
  its diagram, are refused.
  - Fonts are Sinar Bold for the heading, Sinar Regular for the body, Sinar SemiBold for the pill and
    step labels, and Sinar Medium for the CTA. Inter is the fallback for unsupported glyphs, and copy
    is never rewritten.
  - Every font the layout uses is hash-checked against the registry before drawing. Font and mascot
    hashes are recorded in the metadata.
  - Text that doesn't fit is refused, never clipped. Existing images are never overwritten.
- **Dispatcher**:
  - Accepts both slide shapes.
  - Checks the layout's assets.
  - Preflights with the chosen layout.
  - For labelled slides, asks for a waves-only lower half, because the cards are drawn over its
    centre.
  - Reports all rendered text.

Original Met is placed as-is. Only its blank margin is trimmed, and it is multiply-blended so its
near-white ground disappears without any redrawing.

## Candidate

`candidate-labelled-steps-r2.png` (1080x1350; metadata in `candidate-labelled-steps-r2.json`):

- **Background**: the existing generated background from image task `task_826742e34a3f4f3e9412`. That
  task and its `image.png` are unchanged.
- **Copy**: the heading, subheading and CTA are byte-identical to that task's frozen request.
- **Diagram labels**: that brief predates the structured fields, so the pill and step labels were
  entered by hand from Gary's visual direction for this review only. A real run needs Gary to
  output them in `diagram`.
- **Assets**: Met `76ff2fa5…`, Sinar Bold `830e9d37…`, Regular `fb29c198…`, SemiBold `59f51d6b…`,
  Medium `0dd2f06d…`, all matching the approved registry. No fallback glyphs were needed.

## Focused checks

`focused-checks.txt` covers four test files, with private-asset checks enabled:

- `tests/test_image_layouts.py` (new), `tests/test_image_jobs.py` and `tests/test_image_worker.py`
- `tests/test_content.py`, the existing contract tests

All 38 checks passed with none skipped. No baseline suites, mutation campaigns, model jobs or
provider calls were run. The dispatcher check swaps the image turn for a synthetic background.

## Needed later (not applied)

1. **Gary procedure** (`metricer-ai-skills`): instruct Gary when to choose `p3-labelled-steps`. The
   procedure must say to copy the pill and step labels verbatim from the selected copy or visual idea,
   and to report missing labels rather than invent them. Without this, Gary can still return
   `p3-header`.
2. **Release and deploy**: a new release is needed for both services.
   - `content.py` changes Gary's output schema hash and the content prompt-code hash.
   - `render.py`, `jobs.py` and `dispatcher.py` change the image path.
3. **Image policy** (`/etc/metricer-relay/image-dispatch.json`): this is a reviewed root-owned change.
   - `renderer_sha256` must become the merged `render.py` hash. On this branch it is `5aa347d5…`;
     deployed it is `1f816a53…`. The worker refuses until this is updated.
   - `provider_sha256` is unchanged.
   - `asset_ids` already include Sinar SemiBold and Medium and Inter.
   - Expiry and allowances must not be extended as part of this.
4. **Acceptance**: after deploy, one Gary brief with `p3-labelled-steps`, then one image via Tim.
   Don't repeat this while a policy pin is stale.

## Limitations

- The renderer supports exactly three steps and one pill.
- The icons are fixed conceptual glyphs: capture, stage change and check.
- The background refill mirrors generated waves into the card column. It assumes a waves-style
  lower half.
- `p3-header` now verifies Inter up front: a registry without Inter fails before drawing instead of
  only when a fallback glyph is needed.
- `p3-header` rendering is otherwise unchanged.
