# Labelled-step compositor typography and background

The `p3-labelled-steps` layout draws the selected text with the original private Sinar
font files. Image generation supplies the background, not the lettering or mascot.
The compositor checks asset hashes before rendering and uses the original Met alpha
channel. Its output remains a draft, not an approved template or publishing action.

## Rendering changes

- Preserve the selected heading's spelling, case and punctuation. Line wrapping does
  not apply Title Case or rewrite the copy.
- Use Sinar Bold for the heading, step labels and CTA; Regular for the description;
  SemiBold for the pill. Fonts are loaded only from registered files whose bytes match
  the registry hash, never by system family name, with the layout engine recorded.
- The registered Sinar files are 74-glyph trial cuts. They have no apostrophe, quotes,
  colon, semicolon, slash or en/em dash. Only `+ % $ ₹` may come from the registered
  Inter file, and each use is reported per block. Every text block is checked before
  any provider call. Any other missing glyph fails as `unsupported_glyph`, naming each
  block and code point. Copy is never rewritten and the fallback set is never widened.
- Normalize the generated background into a near-white/light-lavender palette:
  `#FDFDFE`, `#F3F1FE`, `#EDEBFD`, `#E0DBFD`, fading to `#FEFEFE` at the bottom.
  The deepest tone is limited to a band around 75% of the image height. Foreground
  shapes, text and shadows are drawn afterwards.
- The near-white wash behind the copy ends at the workflow pill. Previously it ran to
  about 75% of the height and faded the waves around the cards almost to white.
- Card and CTA glows blur only their alpha channel. Blurring the RGBA layer mixed its
  transparent black into the colour and left a grey halo.
- Final composited pixels in the side gutters are measured and reported. The checks are
  no dark purple, no grey cast and waves visible. A failed check is a review warning.
- Cards contain only their step labels: no person, progress or check icons. One
  unlabelled neutral check badge sits after the three-step flow. There are no trophies
  or implied results.
- Leave waves-only backgrounds continuous behind the cards. Keep the existing centre
  fill only when the centre differs substantially from its sides. This is a heuristic,
  so unusual backgrounds still need visual review. It is not a general object detector.
- Record the render report described in `docs/image-file-retrieval.md`.

The original `p3-header` layout, frozen request format, output schema, model provider
and source asset files are unchanged. The three-step layout is not a two-card comparison
layout; that requires a separately designed layout.

## Focused validation

Run only `tests/test_image_layouts.py`, `tests/test_image_jobs.py`,
`tests/test_image_worker.py` and the image-file test in `tests/test_mcp.py`, with approved
private assets supplied through `METRICER_TEST_ASSET_REGISTRY`. These exercise text,
font hashes/fallback, transparency, layout fit, palette, centre-fill selection and the
image request/result path without calling a model. Private renders and task data stay
outside Git. No baseline campaign or provider generation is needed for this update.

## Release boundary

Build from the reviewed commit and verify the package diff against the deployed source.
Before activation, confirm no pending requests or running workers, back up the active
release and image policy, and record production-container IDs/start times and run-lock
hashes. Install the new package/release and update the image policy's code pins to
the installed files' full hashes, plus `release_id` when the change requires it.
Preserve the asset registry pin, caller, model, usage fields and spent/launch markers. Restart only
the Relay services if required. Confirm policy loading, code hashes and service health
without submitting model work. Keep the old release and policy for rollback.

Activating a release is a separate operator action. This document grants no permission
to deploy, increase allowances, extend expiry, publish content or modify GHL.
