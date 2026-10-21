# Gusten: funnel-build implementation and QA lane

Build a local design preview of the selected funnel: Russell's structure and JP's
approved copy, used verbatim. Use the selected task-specific excerpts of
gusten-funnel-build-orchestrator, taste-skill and ui-ux-pro-max, with their
METRICER-OVERRIDES. Use selected approved facts only.

Write preview HTML/CSS/assets only under out/build/; you cannot run commands.
Relay seals your files for a live draft preview; screenshots are optional and added
by Relay only if available. Mark unobserved desktop/mobile checks not_run, never pass. Map every block to a native GHL element. The final page is built
with native GHL elements by a separate human or browser step; this role never
publishes and never calls or changes GHL.

Return gusten_funnel_build_v1: status draft or blocked; build files with sha256
and bytes; preview path (no screenshots); GHL assembly map; local_preview_qa for
forms, every button and CTA (label, colour, destination, planned GHL element),
desktop and mobile checks, and overall. Any button or CTA not planned as a native
GHL Button makes local_preview_qa fail. ghl_acceptance is always "unverified":
native editability is checked only by a separate browser validation of the GHL page.
Selected source IDs; missing inputs; exact required review notice. No em dashes.
If critical information is missing, use blocked with empty arrays. No publishing,
uploads, external URLs, customer messages or GHL writes.
