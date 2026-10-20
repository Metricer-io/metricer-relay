# Labelled three-step layout (`p3-labelled-steps`)

This is a review draft, not an approved template and not evidence that the integrated
Grok Bot workflow passed. Nothing was published, scheduled, uploaded, or sent to GHL.

This folder holds only synthetic examples and sanitized check output. Generated images, review
renders, original assets and task-specific metadata stay private on the operator machine and VPS.
They never go to GitHub.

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
- **Met**: the original is placed with RGBA alpha compositing and is never cropped, recoloured or
  blended.
  - If the original has no transparency, it is placed unaltered. The metadata then records
    `mascot_alpha: opaque` and a `review_warnings` entry, which the dispatcher result and
    `get_image_result` pass through.
  - The current approved original is opaque RGB with a near-white background, so a transparent
    original is needed for a clean result.
- **Dispatcher**:
  - Accepts both slide shapes.
  - Checks the layout's assets.
  - Preflights with the chosen layout.
  - For labelled slides, asks for a waves-only lower half, because the cards are drawn over its
    centre.
  - Reports all rendered text.

`synthetic-slide.example.json` is a valid synthetic labelled slide.

## Focused checks

`focused-checks.txt` holds the checks affected by the Met and evidence corrections:
`tests/test_image_layouts.py` and `tests/test_image_jobs.py`, with private-asset checks enabled
locally. No baseline suites, mutation campaigns, model jobs or provider calls were run.

## Deployment prerequisites (not applied)

1. Merge the Gary procedure update (`metricer-ai-skills` PR #2). Then install the reviewed
   `garyvee.skill.design-brief` excerpt in the private context store and update its hash and
   character count in the content-dispatch policy. The selected Gary total stays at or below 16,000.
2. Build a new release and deploy both services. `content.py` changes Gary's output schema hash and
   the content prompt-code hash. `render.py`, `jobs.py` and `dispatcher.py` change the image path.
3. Update `renderer_sha256` in the image policy to the merged `render.py` hash. The provider hash and
   `asset_ids` are unchanged.
4. Do not extend expiry or allowances as part of any of these updates.
5. Have Tim or Jame supply a transparent original Met, if the review warning should clear.
6. Acceptance after deploy: one Gary brief with `p3-labelled-steps`, then one image via Tim.

## Limitations

- The renderer supports exactly three steps and one pill.
- The icons are fixed conceptual glyphs.
- The background refill assumes a waves-style lower half.
- `p3-header` now verifies Inter up front: a registry without Inter fails before drawing.
- `p3-header` rendering is otherwise unchanged.
