# Illustrated visual workflow

JP drafts copy and visual ideas. Jame selects them. Gary returns a structured
design brief. Relay generates text-free artwork and uses the compositor for exact
Sinar text, original Met, cards, procedural waves and the selected CTA. Jame reviews
the downloaded full PNG and render report before any separately approved publishing.

## Choosing a route

- `p3-illustrated`: selected conceptual illustrations, comparisons, process graphics
  or illustrated cards. Requires `visual`; `diagram` must be null.
- `p3-header`: explicitly selected text-and-waves slide. Both `visual` and `diagram`
  are null. Local composition only; no model tokens.
- `p3-labelled-steps`: the existing three-step diagram. `visual` is null and
  `diagram` contains its selected pill and three ordered labels.

The held text-only checklist PR is not required for this route. No existing brief
or image record is migrated. Old stored briefs remain valid without `visual`;
null values are omitted from old request payloads to preserve historical shapes.
The Gary structured-output schema changes for new jobs; inspect the new manifest
instead of expecting the old schema hash. MCP tool names/parameters stay the same.

## Gary's visual specification

```json
{
  "layout": "p3-illustrated",
  "diagram": null,
  "visual": {
    "arrangement": "comparison",
    "items": [
      {"label": "Selected left label", "caption": "", "art_direction": "A conceptual rounded purple profile"},
      {"label": "Selected right label", "caption": "", "art_direction": "A conceptual purple magnifier over a profile"}
    ]
  }
}
```

Allowed arrangements: single (1 item), comparison (2), flow (3 or 4) and grid
(4 items in 2x2 cards). Labels and captions are exact selected copy, not permission
to invent extra claims. Missing labels go into Gary's missing inputs. An absent
label or caption is an empty string; unlabelled artwork does not require invented copy. Art directions describe concepts without lettering,
company logos, performance claims or fabricated customer proof.

All labels/captions join heading, description and CTA in the frozen image preview,
manifest and delivery check. Artwork subjects and arrangement are also manifest-bound.
The selected visual specification is checked before a provider call; clipping is
refused rather than truncating text. The illustrated heading fits within 84–112 px;
body is 38 px (up to 3 lines); card labels 32–40 px (up to 2 lines), captions 28 px
(up to 2 lines). These finite layouts do not implement arbitrary freeform artwork.

## Artwork and evidence

The provider receives the registry-verified style reference and a generated spatial
guide showing artwork boxes only. No original font binaries are sent. Prompt
directions are quoted data. The provider generates one illustration sheet; the
compositor takes pixels only from declared artwork regions. All other pixels,
cards, text, waves and Met are drawn or composited deterministically. The original
generated sheet is retained privately under the existing image-size bound.

The report records source sheet hash/dimensions, crop coordinates, actual font runs,
asset hashes, mascot alpha, style reference and guide hashes, model usage and
execution mode. Outside-box provider scenery is not composited. Human review of
the artwork itself is still necessary: a prompt and spatial guide cannot guarantee
that a generative model never draws unwanted marks or misplaces an object. No OCR
or pixel-level similarity to a historical browser image is claimed.

## Release and operation

Release changes content.py, snapshot.py, images/jobs.py, images/render.py and
images/dispatcher.py. Restart both services because the public service validates
new Gary output/manifests and the private service runs the worker/compositor.
Update the image policy renderer hash/release ID. Update only the Gary skill
entry hash/character count in the content policy and matching private registry
from the reviewed canonical skill. Preserve the caller, model, assets, limits,
expiry, OAuth grants and all prior tasks/results.

Tim should load the updated Gary design procedure; the Relay supplies its reviewed
excerpt on every new Gary run. Do not reuse a prepared request across a policy
change. Do not resubmit completed test slides merely to demonstrate deployment.
The next approved real illustrated draft uses the existing submit/inspect/start
and submit-image/start/get-image-result/download workflow, with no automatic retry.
