# Retrieving the full image file and its render report

`get_image_result` returns an inline image for review. MCP clients usually display that as
a scaled preview. It is not the supported way to keep the file. Use one of these, all
behind the existing OAuth connection and the same per-caller ownership check. There is
no public link, no new OAuth client, no credential in a URL and no file path argument.

| Need | MCP call |
|---|---|
| State, `image_sha256`, warnings | `get_image_result(image_id)` |
| Original 1080x1350 PNG | `get_image_file(image_id)`, or read resource `relay://images/<image_id>/image.png` |
| Render report (JSON) | `get_image_file(image_id, part="report")`, or read resource `relay://images/<image_id>/report.json` |

`get_image_file` returns two content items:

1. JSON text: `image_id`, `part`, `resource_uri`, `mime_type`, `bytes`, `sha256`
   (and `width`/`height` for the PNG).
2. An embedded MCP resource: the exact stored bytes as a base64 blob with that URI and
   MIME type. The PNG is never resized or re-encoded.

## Steps for Tim

1. Call `get_image_result(image_id)`. Continue only if `state` is `succeeded`. Note
   `image_sha256`; `full_file.resource_uri` names the resource.
2. Call `get_image_file(image_id)`, or ask the client to read
   `relay://images/<image_id>/image.png`. Save the embedded resource (the decoded blob)
   to a file, for example `relay-image.png`, without opening and re-saving it in an editor.
3. Verify the bytes:
   - macOS: `shasum -a 256 relay-image.png`
   - Linux: `sha256sum relay-image.png`

   The printed hash must equal both `sha256` from step 2 and `image_sha256` from step 1.
   Check the dimensions with `sips -g pixelWidth -g pixelHeight relay-image.png` (macOS) or
   `file relay-image.png`; they must be 1080 x 1350.
4. Call `get_image_file(image_id, part="report")` for the report. Its `image.sha256` must
   match the same hash.

If any hash differs, treat the file as unverified and do not use it.

## Client limitation

Whether a client can save an embedded resource or a `resources/read` result as a file
depends on the client. This repository cannot verify that Grok Bot exposes either as a
downloadable file. If Tim's client only shows a preview, or only gives the agent the
base64 text, the bytes cannot be verified in that client. Report that limitation as it
is; do not substitute a screenshot or preview. The operator can still copy the sealed
file from the private result store and check it against the same SHA-256.

The connector's tool list changes (one tool added). Clients that cache the tool catalog
need to refresh it before `get_image_file` appears.

## The render report

Images produced after this change carry `report_version`
`metricer-relay.render-report/v1`:

- `image`: dimensions, byte size and PNG SHA-256.
- `identity`: the policy's `release_id` (when recorded), Relay version and the renderer,
  provider, image-policy and asset-registry hashes.
- `source`: design job, design hash, slide index and manifest hash.
- `generation_inputs`: what the image provider was given, kept separate from the
  compositor's assets: the style-reference asset id, its registry-verified SHA-256 and
  size, and the number of reference images supplied.
- `generated_background`: SHA-256 of the generated background, which is kept privately.
- `composition`: every drawn line with its actual font runs (asset id, font SHA-256,
  symbol fallback flag), the permitted fallback glyphs and their blocks, every asset used
  with its hash, the Met placement, card/badge boxes, the palette targets, and final-pixel
  palette measurements and checks. It also records background decisions: fit, centre
  fill, recolour, copy wash rows and glow method.

Images made before this change return `report_version: null` with only what was
recorded then. Missing historical evidence is not reconstructed.

## Failure categories

Failed images include `error_category`: `missing_asset`, `hash_mismatch`,
`unsupported_glyph`, `font_load_failure`, `policy_mismatch`, `provider_failure`,
`timeout`, `layout_fit`, `invalid_request` or `internal_error`. The message names asset
ids or the caller's own characters, never private paths, credentials or provider payloads.
Earlier failed records keep their original text and have no category.
