# Procedural Metricer header layout

Header slides (`p3-header`, including legacy briefs without a layout field) now use
code-drawn abstract lavender ribbons. They no longer generate background scenery.
An existing source image argument is ignored for this layout; it remains used by
the labelled-step layout, whose provider behavior is unchanged.

The approved direction uses original registered Sinar Bold up to 134 px for the
heading, Sinar Regular 52 px for descriptions, and Bold 40 px for CTAs. The text
column starts at x60 and is 960 px wide. Heading fit can reduce the size to 84 px,
with at most three lines. Descriptions have at most three readable lines and
preserve explicit rows, prefer sentence boundaries, and avoid isolated last words.
Content that cannot fit is refused, never dropped or rewritten. These are template
defaults, not claims about the exact font sizes in flattened reference images.

Met is the hash-verified original, scaled without cropping, recolouring or changing
its aspect ratio. Its transparent padding is accounted for when placing the visible
right edge at x1024 and top at y48. Its alpha status is recorded; opaque originals
still produce a review warning. The palette is #FDFDFE, #F3F1FE, #EDEBFD, #E0DBFD,
and #FEFEFE. No generated objects, text, noise, icons, cards or page numbers appear
in this header background. Free-text design notes do not add graphic elements.

## Existing Relay interface

Use the same submit/start/get-image-result flow and owner-scoped file retrieval.
No new tools, parameters or output-contract fields are needed. Header requests
still validate policy/manifest/caller/asset hashes, preflight text, consume their
one-shot job marker and obey any configured Relay run cap. They launch no provider
or worker container and report zero model tokens with `model: null`.

The render report records `execution.mode: local-compositor`, `model_invoked: false`,
no supplied style references, and no generated background. Composition records the
procedural generator/version, actual background PNG hash, pinned renderer hash,
font runs, assets used, geometry, Met alpha status and final-pixel palette checks.
The download format and ownership checks are unchanged.

## Four-row description variant

If the ordinary three-line description overflows, a header with an empty CTA can
use the bounded `four-rows-with-support` variant. Its frozen description must be
exactly five complete sentences, ending in `.`, `!` or `?`, separated by whitespace.
The first four become separate 48 px Sinar Regular rows, each fitting the 960 px
column without wrapping. The fifth becomes 42 px supporting text, at most two
lines. These are formatting rules, not semantic inference from the design notes.
Every word/punctuation mark remains from the frozen description, in order.

The renderer records `layout_variant`, individual row font runs and bounding boxes,
and supporting-text size and baseline. It rejects extra/unfinished sentences,
oversized rows/supporting text, and an overflowing description with a CTA. Other
long descriptions remain unsupported. No icons, bullets, numbers, cards or new text
are inserted. Descriptions already fitting three lines keep their original layout.

This works with existing Gary briefs, image requests, tools and output contracts:
no new layout enum, source mutation, model run or schema-policy update is needed.
The standard frozen-description and owner checks still cover all rendered text.
The header remains text plus ribbons, not an arbitrary illustration engine.

## Deployment boundary

This change is not a deployment. A reviewed release must update only the image
policy renderer_sha256 and release_id to the merged release, then restart only
metricer-relay-content, the service that runs the image renderer. The provider hash,
asset registry, OAuth identity, content policy, run limits and existing job records
do not need changes. Prepare a fresh request after deployment; never modify an
old frozen request or convert a failed job into success.

Validation uses focused header/dispatcher checks with synthetic copy and private
registered assets. Original font/image binaries, private task IDs and campaign
renders are excluded from this repository. No generation is needed for these tests.
