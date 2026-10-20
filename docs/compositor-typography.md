# Labelled-step compositor typography and background

The `p3-labelled-steps` layout draws the selected text with the original private Sinar
font files. Image generation supplies the background, not the lettering or mascot.
The compositor checks asset hashes before rendering and uses the original Met alpha
channel. Its output remains a draft, not an approved template or publishing action.

## Rendering changes

- Preserve the selected heading's spelling, case and punctuation. Line wrapping does
  not apply Title Case or rewrite the copy.
- Use Sinar Bold for the heading, step labels and CTA; Regular for the description;
  SemiBold for the pill. Use Inter for any character the selected Sinar font lacks.
  Reject characters missing from both fonts.
- Normalize the generated background into a near-white/light-lavender palette:
  `#FDFDFE`, `#F3F1FE`, `#EDEBFD`, `#E0DBFD`, fading to `#FEFEFE` at the bottom.
  The deepest tone is limited to a band around 75% of the image height. Foreground
  shapes, text and shadows are drawn afterwards.
- Leave waves-only backgrounds continuous behind the cards. Keep the existing centre
  fill only when the centre differs substantially from its sides. This is a heuristic,
  so unusual backgrounds still need visual review. It is not a general object detector.
- Record font weights, palette, fallback characters and whether centre fill was used
  in the private composition metadata.

The original `p3-header` layout, frozen request format, output schema, model provider
and source asset files are unchanged. The three-step layout is not a two-card comparison
layout; that requires a separately designed layout.

## Focused validation

Run only `tests/test_image_layouts.py` and `tests/test_image_jobs.py`, with approved
private assets supplied through `METRICER_TEST_ASSET_REGISTRY`. These exercise text,
font hashes/fallback, transparency, layout fit, palette, centre-fill selection and the
image request/result path without calling a model. Private renders and task data stay
outside Git. No baseline campaign or provider generation is needed for this update.

## Release boundary

Build from the reviewed commit and verify the package diff against the deployed source.
Before activation, confirm no pending requests or running workers, back up the active
release and image policy, and record production-container IDs/start times and run-lock
hashes. Install the new package/release and update only the image policy's
`renderer_sha256` to the installed renderer's full hash. Preserve the asset registry
pin, provider pin, caller, model, expiry, allowances and spent markers. Restart only
the Relay services if required. Confirm policy loading, code hashes and service health
without submitting model work. Keep the old release and policy for rollback.

Activating a release is a separate operator action. This document grants no permission
to deploy, increase allowances, extend expiry, publish content or modify GHL.
