# Compositor fonts, waves, report and full-file retrieval

Review notes for `fix/compositor-report-download`. Private renders, task data, fonts and
generated images are kept outside Git. Measurements below were taken from the latest
production image (release `6712b6c`) and its original generated background.

## Root causes established by evidence

1. **The waves faded because of the copy wash, not the palette.** Gutter pixels of the
   recoloured background alone reach the light and main tones (`#F1EFFE`, `#EEECFD`) from
   row 700. The old wash was a linear gradient that stayed opaque to row 637 and
   cleared only at row 1016. Its alpha was still 215 to 42 between rows 700 and 950, so
   those rows became `#FBFBFE` to `#EAE6FD`. The palette metadata was correct; the final
   pixels were not.
2. **The grey cast was the glow.** The shadow layer was RGBA with transparent black and
   was Gaussian-blurred before compositing. Pillow's blur does not premultiply, so the
   colour at the glow edge became (19,17,48) instead of (99,91,255) and composited as
   `#F5F5F7`. That explains gutter samples with blue channel 245, below every palette
   colour. Pillow's RGBA resize does premultiply, and was checked separately.
3. **No font fallback was used.** The report listed no fallback glyphs, and the pixels
   agree. Stem widths of the first heading line exactly match Sinar Bold at 124 px
   (18,15,15,19,18…), not SemiBold (16,13,14,16…). The line's ink width of 687 px fits
   Sinar Bold's 694 px box, not Inter 700's 748 px box. The registered files are
   74-glyph trial cuts with usWeightClass 700/600/500/400. Any visual difference from the
   references is the font itself; no substitution was made.
4. **Card icons were the renderer's own.** `compose_steps` drew fixed
   capture/stage/check icons in every card. The selected brief asked for cards without
   illustrations and an unlabelled neutral check badge after the flow.
5. **Full-file retrieval had no supported route.** `get_image_result` returns an inline
   MCP image that clients preview at reduced size, with no way to keep the file.
6. **Failures were opaque.** Every worker failure was `failed closed (ValueError)`.
   The historical exhausted-allowance failure was diagnosed only from operator evidence.
   That record is unchanged here.

## Changes

- `render.py`: registered-font enforcement and block preflight; symbol-only fallback
  with per-run reporting; categorised `CompositionError`; layout computed before the
  background, so the wash stops at the pill; alpha-only glow blur; text-only cards and
  a separate check badge; final-pixel palette measurement; render report fields.
- `dispatcher.py`: glyph preflight before the launch marker and provider call; safe
  `error_category`; the generated background kept privately (0600); report identity
  and source fields.
- `provider.py`: `ImageWorkerTimeout` distinguishes the timeout category.
- `jobs.py`: optional, strictly formatted `release_id` in the image policy; one
  `sealed()` read used by results and reports; failed results expose `error_category`;
  older results return the report fields they recorded, never reconstructed ones.
- `server.py`: `get_image_file` (embedded resource) and two owner-checked resource
  templates under `relay://images/`.

## Validation

Focused tests only, run with private assets through `METRICER_TEST_ASSET_REGISTRY`:
`tests/test_image_layouts.py`, `tests/test_image_jobs.py`, `tests/test_image_worker.py`
and the new image-file test in `tests/test_mcp.py`. No model, provider or full-suite run.

Mutation checks: restoring the old wash fails the wash test with an unfaded pixel
mismatch at row 592. Restoring the RGBA-blurred glow fails the card test with a grey
halo pixel (blue 219).

One private deterministic self-check render was made on the VPS with the production
virtualenv (Pillow 13.0.0, FreeType 2.14.3, Raqm). It reused the original generated
background and frozen selection and ran from the staged branch code, not the
installed package. Nothing deployed or running was touched. It is a review artifact,
not a Relay result.

## Deployment (not done; needs Jame's approval)

1. Merge after review and build the release from the merge commit.
2. Preflight: no queued image requests, no running workers. Record the service states,
   production container IDs and start times, and the run-lock hashes.
3. Back up the active release link, package directory, `/etc/metricer-relay/image-dispatch.json`
   and the content policy.
4. Install the release. In the image policy, change only `renderer_sha256` and
   `provider_sha256` to the installed files' full hashes, and add `release_id`. Keep
   version 2, null caps and expiry, the caller, model, asset pins and all markers.
5. Restart `metricer-relay-content` and `metricer-relay-it`. Verify both services are
   active, unsigned MCP is 401, the policy loads, the code hashes match, and an
   authenticated `list_tools` shows 11 tools and the two resource templates. Do not
   submit model work.
6. Tim refreshes the connector's tool catalog.

## Rollback

Restore the previous release link and package directory, restore the backed-up image
policy (its old renderer/provider pins match the old code), and restart the two
services. Images made with the new code keep their result packets and stay readable by
the old `get_image_result`. The old code ignores `report` and `error_category`.
