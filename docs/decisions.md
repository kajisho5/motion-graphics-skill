# Architecture Decision Records

## ADR-9: a custom `font_file` render runs with its own working directory, not a full path

**Decision**: when an element uses a custom `font_file`, `executor._argv()` passes ffmpeg-skill's `--font-file`
a bare file name (e.g. `font.ttf`, no path at all) and `adapter.FfmpegSkill.run_tool()` runs that one invocation
with `cwd` set to the font file's own directory, instead of ffmpeg-skill's usual working directory. Every other
path in the same command (`stage_input`, `stage_output`, `--image`) stays a full absolute path, unaffected by the
`cwd` change, and `load_brand(None)` (the only other thing these scripts might read relative to `cwd`) never
touches the file system when `--brand` is not given, which this skill never passes.

**Why**: `ffmpeg-skill/graphics` and `ffmpeg-skill/overlay` embed `--font-file` into a `fontfile=...` *filter*
option (drawtext), escaping it themselves (backslash-escape the colon, forward-slash the separators). On some
Windows ffmpeg builds this still fails to parse a drive-letter path there ("No option name near ...", "Invalid
argument") -- confirmed by reproducing the exact same failure regardless of which slash convention or escaping
this skill fed it, since ffmpeg-skill's own escaping function round-trips any input through `pathlib.Path` and
always re-normalises it to the same canonical form before escaping. Since a relative, cwd-based file name needs
no escaping at all, giving the invocation a working directory that already contains the font sidesteps the
Windows-specific parsing failure entirely, without this skill building the filter string itself (ADR-1) and
without touching ffmpeg-skill. It generalises to any future ffmpeg build with the same quirk, not just the one
observed in CI.

## ADR-1: No raw ffmpeg filters, ever, at the request boundary

**Decision**: `filter`, `filters`, `filter_complex`, `vf`, `af`, `command`, `commands`, `argv`, `args`, `cmd`,
`shell`, `exec`, `executable`, `script`, `env`, `cwd`, `eval`, `expression` are rejected recursively anywhere in a
request document (`model.FORBIDDEN_KEYS`).

**Why**: this Skill executes a typed specification produced by another (possibly LLM-driven) caller. A field that
could carry a raw filter or command is a direct path to arbitrary code/behavior on the render host. Every visual
capability this Skill offers is instead a named, range-checked parameter mapped by `executor.py` onto exactly one
ffmpeg-skill CLI flag.

## ADR-2: Only `fade`, with fixed both-direction semantics, is a configurable Animation

**Decision**: the only Animation kind a request may specify is `{"kind": "fade", "parameters": {"duration": ...}}`,
and it always fades in at the element's `start` and out at its `end` over the same `duration`.

**Why**: `ffmpeg-skill/overlay --fade` (the only delegate that supports timed opacity) always applies both the
in-fade and the out-fade together whenever both `--start` and `--end` are given — its `alpha_expr` multiplies both
terms whenever `end` is not `None`. There is no flag to select "in only" or "out only" over a bounded window.
Approximating one by omitting `--end` would also cancel the element's own timeline end (the overlay would then
persist to the end of the video), which is a correctness bug, not a feature. Rather than build a custom filter
expression to get partial-fade semantics (forbidden by ADR-1), this Skill exposes exactly what the engine can do.

`slide`, `move`, `scale`-over-time, and arbitrary opacity keyframes are **not implemented** for the same reason:
`ffmpeg-skill/overlay` takes a static position and a static `--scale`/`--scale-percent`; `lower_third`'s slide is a
fixed, non-configurable built-in of the `graphics.py` template. See `model.UNSUPPORTED_ANIMATIONS`.

## ADR-3: `title`/`lower_third` do not accept a configurable `animation` field at all

**Decision**: passing `animation` on a `title` or `lower_third` element is `UNSUPPORTED_OPERATION`, not a silently
ignored field.

**Why**: `ffmpeg-skill/graphics --template title|lower-third` bakes in a fixed 0.3s fade (title) or slide+fade
(lower-third) with hard-coded timing inside the template itself — there is no flag to change it. Accepting an
`animation` field we cannot honor and rendering anyway would misrepresent what the output actually contains.

## ADR-4: Elements render in `(start, id)` order, not request-list order

**Decision**: `GraphicsDocument.ordered_elements()` always sorts by `(start, id)` before rendering, regardless of
the order elements appeared in `document.elements`.

**Why**: each element is a full-frame ffmpeg-skill invocation applied to the previous stage's output. For the
composited result to be deterministic and independent of how a caller happened to list elements (map iteration
order, agent output order, etc.), the execution order itself must be canonical. This is an execution-order
decision only — it does not alter any element's own validated `start`/`end`, and it is not a "fix" to an invalid
timeline (an invalid timeline is still rejected, never repaired).

## ADR-5: Only non-final stages are cached/reused; the requested output always (re)renders

**Decision**: for a document with N elements, stages `0..N-2` write into
`<workspace>/.motion-graphics/<document_id>/<identity[:16]>.<ext>` and are reused when a manifest + sha256 match.
Stage `N-1` always renders directly into `document.output.path` and is always fully re-validated.

**Why**: mirrors `audio-production-skill`'s pattern (its exports are not reused, only intermediates are). The
artifact a caller asked for should always reflect exactly what render just did, including reprobing it, even when
earlier stages were skipped. This also means a single-element document (the common case) never touches the cache
directory at all — it renders directly into the requested output.

## ADR-6: Identity never includes an absolute path or anything machine-specific

**Decision**: `executor._identity_parameters()` replaces `image_path` with `{sha256, size}` and `font` with its
resolved provenance (`font_id` or `font_file_hash`) before hashing. Absolute paths, timestamps, and UUIDs never
enter an identity.

**Why**: STEP 13 requires that identical input + specification + skill/engine version render identically, and
that machine-specific data not leak into artifact identity. Two workspaces with the same video content and the
same specification, but different absolute paths, must produce the same identity and the same cache hits.

**Scope note**: `document_id` (the `.motion-graphics/<document_id>/` folder name) is hashed from the *raw* request
(unresolved asset paths, no `crf`/`preset`) -- it only needs to be a stable folder name, not a trust boundary, so
two unrelated documents sharing one by coincidence is harmless: every file inside is still named by its own full
per-stage identity (which *does* include the resolved sha256, font, `crf`, and `preset`, per stage above), and
`_reusable()` re-verifies that file's actual sha256 against its manifest before ever trusting it as a cache hit.

## ADR-7: Unknown font / missing asset is a hard failure, never a silent substitution

**Decision**: an unrecognised `font_id` is `MISSING_INPUT`; a `font_file`/`image_path` that does not resolve is
`INVALID_INPUT`/`PATH_NOT_ALLOWED`. This Skill never falls back to a different, available font or asset and
reports success.

**Why**: STEP 12 explicitly forbids exactly this. A silent substitution would make a passing render silently wrong
(the wrong typeface, the wrong logo) with no signal to the caller.

## ADR-8: `shape` is not implemented in this contract; it needs a design decision here, not a new ffmpeg-skill tool

**Superseded by ADR-22 (2026-10-31)**: the design decision this ADR asked for has been made and `shape` is implemented.

**Decision**: `shape` is declared in `model.UNSUPPORTED_ELEMENT_TYPES` and never appears as `supported` in
`contract`/`doctor`. (`chapter`, `bug`, `progress`, and `countdown` were in this list too, at various points,
until ADR-11/ADR-12/ADR-13/ADR-14 implemented them one PR at a time. ADR-19 later implemented `sticker`, `hook` and
`meme`, graphics templates ffmpeg-skill added after this ADR was written, so "every template `ffmpeg-skill/graphics`
exposes" was true when ADR-14 landed and has to be re-checked against the checkout whenever ffmpeg-skill releases.)

**Corrected 2026-10-29 -- the original reason was wrong.** This ADR first said `shape` has "no typed delegate anywhere
upstream" and "is blocked on `ffmpeg-skill` gaining a typed shape tool first". That is not so. `ffmpeg-skill/background.py`
(0.11.0: a silent, exact-size solid-colour or gradient clip generated from no input) plus `ffmpeg-skill/overlay.py
--video` (a positioned, scaled, opacity-controlled, time-bounded layer) draw a rectangle with no raw filter
construction, so ADR-1 holds. Checked on ffmpeg-skill 2.10.8: a 300x40 `background.py` clip composited with
`overlay.py --video --position 40,300 --opacity 0.85 --start 1 --end 3` gives a semi-transparent rectangle at that
position in exactly that window. Issue #10 item 1 made the same observation. Not checked: rounded corners, a border,
rotation -- a rectangle is all that composition is known to give.

**What actually blocks `shape`**: `executor._argv()`, the stage identity (ADR-5/ADR-6) and the per-element `StageResult`
all assume one delegate call per element, and a rectangle is two (generate the clip, then composite it). Whether it
becomes two stages for one element, or one stage with a derived intermediate, and how the generated clip is identified
and cached, is a design decision to make before touching `model.py`/`executor.py`. It is not a missing upstream
capability, and building a filter string here to avoid the question is still ruled out.

## ADR-10: `provides` publishes cross-repository Capability ids, with `text_overlay` and `image_overlay` sharing one id

**Decision**: `contract.py` adds a top-level `provides` list, one entry per `model.ELEMENT_TYPES` key, each with a
Capability id, a `lifecycle`, the `tool_id` (always `motion-graphics/run`, this Skill's one execution tool) and the
`element_type` it maps to. The ids are `title` -> `motion_graphics.title_card`, `lower_third` ->
`motion_graphics.lower_third`, and both `text_overlay` and `image_overlay` -> `motion_graphics.overlay`.

**Why**: this anticipates `kajisho5/AI-video-production-OS`'s Capability registry, so it can eventually resolve
"who provides `motion_graphics.title_card`" without hardcoding this repository. `ELEMENT_TYPES` has no
capability-shaped id of its own, so these ids are a new naming decision, not a mechanical derivation — they match
the ids assigned to this Skill in that project's `docs/CAPABILITY_MATRIX.md` and the entry shape its
`registry/contract.py` actually validates (`id`/`tool_id`/`lifecycle`, extra fields ignored) — verified directly
against both files' real content, not assumed from a description. As of this writing that content lives on that
repository's not-yet-merged architecture branch, not its `main` (which carries only a placeholder README) — this
is one of several ecosystem Skills adding `provides` ahead of that branch landing, kept here in
`contract.CAPABILITY_IDS` as this repository's own source of truth in the meantime, to be reconciled if the
merged spec ever assigns different ids. `text_overlay` and `image_overlay` share `motion_graphics.overlay` because
that matrix already treats them as one capability ("free-form text, image/logo overlay"), not two — `title` and
`lower_third` each keep their own built-in-template id. **Superseded 2026-10-30:** `text_overlay` now has its own id,
`motion_graphics.text_overlay` (`image_overlay` keeps `motion_graphics.overlay`). The OS registry keys capabilities
by id, so a shared id made the two element types indistinguishable there; one id per element type. Additive: a new top-level key derived from `ELEMENT_TYPES`,
saying nothing `element_types[]` doesn't already say, only indexed by Capability id instead of element type.

## ADR-11: `bug` is implemented; its `position` is a closed-vocabulary `string`, not a new parameter type

**Decision**: `bug` (a persistent text watermark in one of four corners, `ffmpeg-skill/graphics --template bug`) is
implemented and removed from `UNSUPPORTED_ELEMENT_TYPES`, per ADR-8's own "natural candidate for a follow-up PR"
note. It gets a `builtin_fade` animation (the same fixed 0.3s alpha fade `title` uses) and three parameters:
`title` (required), `position` (optional, default `top-right`), `text_color` (optional). Its capability id is
`motion_graphics.bug`, added to `contract.CAPABILITY_IDS` (ADR-10).

**Why not a full `position` type**: ffmpeg-skill/graphics's `--position` for `bug` is an argparse `choices` of
exactly four corner names (`top-left`/`top-right`/`bottom-left`/`bottom-right`) — no `{x, y}` support at all,
unlike `text_overlay`/`image_overlay`'s 9-way `position` type (which also accepts an explicit pixel offset).
Reusing the `position` type as-is would silently accept values (`"top"`, `"center"`, `{"x": .., "y": ..}`) that
`ffmpeg-skill/graphics` itself would then reject with an argparse error — a `TOOL_ERROR` surfaced from a
downstream process failure instead of a clean `INVALID_REQUEST` at the request boundary, and exactly the kind of
gap STEP 19/20's "verify, don't assume" principle warns against letting through unvalidated.

**Why not a new parameter type**: the obvious fix looked like a new `corner_position` parameter type, but
`video-production-agent`'s pinned `MotionGraphicsAdapter.check_contract()` hard-rejects any parameter whose
`type` is not in its own fixed `PARAMETER_TYPES` tuple (`string`, `integer`, `number`, `boolean`, `color`,
`position`, `font`, `path`) — introducing a new type would have made the *entire* contract incompatible with the
already-shipped agent-side integration (confirmed by actually running that repository's pinned compatibility
checks against a live contract with a `corner_position` type: `check_contract()` produced errors where before, and
after this ADR's approach, it produces none — see `CLAUDE.md`'s reproduction recipe). Instead, `position` here is
declared as `{"type": "string", "enum": CORNER_POSITION_NAMES}`: `model._element()`'s existing generic `string`
handling gained one new check (`enum` membership, mirroring the check `_animation()` already did for animation
parameters) rather than a new branch; the agent's own `_typed()` for `"string"` already checks `enum` the same
way, so this needed no changes on that side at all, and was verified compatible without editing
`video-production-agent`.

## ADR-12: `chapter` is implemented; it exposes `primary_color`, not `text_color`

**Decision**: `chapter` (a small chip in a corner, e.g. `"Part 2 -- Setup"`, `ffmpeg-skill/graphics --template
chapter`) is implemented and removed from `UNSUPPORTED_ELEMENT_TYPES`, the same follow-up ADR-8 anticipated. It
shares its argv construction with `bug` in `executor._argv()` (both are `ffmpeg-skill/graphics`'s
`elif args.template in ("chapter", "bug")` branch, taking the same `--title`/`--position` shape), gets the same
`builtin_fade` animation, and its own capability id `motion_graphics.chapter` (added to `contract.CAPABILITY_IDS`,
provisional for the same reason `motion_graphics.bug` is -- ADR-11).

**Why `primary_color`, not `text_color`, and why default position differs from `bug`**: reading
`ffmpeg-skill/graphics.py`'s shared `chapter`/`bug` branch line by line (not assumed to mirror `bug` by analogy)
shows the two templates are *not* symmetric in which color each accepts:

```python
pos = args.position or ("bottom-left" if args.template == "chapter" else "top-right")
box_color = ff_color(primary if args.template == "chapter" else bg, ...)
txt_color = ff_color(bg if args.template == "chapter" else text_c)
```

For `chapter`: the default position is `bottom-left` (not `bug`'s `top-right`); the chip's *box* color comes from
`--primary`/brand primary (`args.primary`); the chip's *text* color is always the brand background color,
completely unaffected by `--text-color` -- `args.text_color` is read into `text_c`, but `text_c` is only used in
the `else` (i.e. `bug`) branch. So `chapter`'s typed parameters are `title`/`position`/`primary_color`, deliberately
*not* `text_color` -- exposing a `text_color` parameter that silently has zero effect on the rendered output would
be exactly the kind of dishonest metadata this Skill's contract is designed never to publish (`model.py` module
docstring: "never guess, never silently repair, never claim support that isn't backed by a real renderer").
`test_chapter_has_no_text_color_parameter` in `tests/test_unit.py` pins this down as a regression test (a
`text_color` key on a `chapter` element must be rejected as an unknown parameter, not silently accepted and
ignored).

Verified end-to-end the same way as ADR-11: `video-production-agent`'s pinned `check_contract()` and
`RealSkillTests`, and the ecosystem registry's `validate_provides_entry()`, all still pass with `chapter` added
(see `CLAUDE.md`'s reproduction recipe).

## ADR-13: `progress` is implemented; it has no `title`, no `position`, and no animation at all

**Decision**: `progress` (a thin bar along the bottom of the frame that fills left-to-right over the element's
own `start`/`end` window, `ffmpeg-skill/graphics --template progress`) is implemented and removed from
`UNSUPPORTED_ELEMENT_TYPES`, the third follow-up ADR-8 anticipated. Its only parameter is `primary_color`
(optional); its `animation` field is `"none"` (not `"builtin_fade"`, and not `"configurable"`) -- `_animation()`'s
existing check (`spec.get("animation") != "configurable"` -> reject any `animation` field at all) already treats
any non-`"configurable"` value identically, so this needed no new validation code, only an honest value in
`model.ELEMENT_TYPES`. Its capability id is `motion_graphics.progress` (provisional, same reasoning as
`motion_graphics.bug`/`motion_graphics.chapter`, ADR-11).

**Why no `title`/`position`, and why `executor._argv()` needed no new branch beyond documenting that progress
falls through it**: reading `ffmpeg-skill/graphics.py`'s `progress` branch shows it never reads `--title`,
`--text-color`, or `--position` at all -- the bar is always full-width, always along the bottom row, driven only
by the shared `--start`/`--end`/`--crf`/`--preset` flags every `graphics` template gets plus `--primary` (already
generic in `executor._argv()`'s trailing color-passthrough block). So `progress` simply falls into the same
`if/elif` chain in `_argv()` with no type-specific branch body at all, rather than because one was written for
it; `test_progress_has_no_title_or_position_parameter` in `tests/test_unit.py` pins down that `title`/`position`/
`text_color` are rejected as unknown parameters for `progress` (none of them would have any effect if silently
accepted).

**Why the animation is objectively "none", not merely "not configurable"**: unlike `title`/`bug`/`chapter`
(each wrapped in a `fade_a` alpha expression, `"builtin_fade"`), `progress`'s filter chain
(`color`+`drawbox`+`overlay`) never references `fade_a` or any alpha expression at all -- the bar's own linear
fill (`-w + w*min(1,max(0,(t-s)/(e-s)))`) is its only motion, driven by the timeline itself, not an opacity curve.
Documenting it as `"builtin_fade"` would have been a factual error about what the renderer actually does, not
just an omission; `"none"` is the honest value. `test_progress_bar_fills_left_to_right_over_time` in
`tests/test_integration.py` verifies the fill actually progresses (an early x-region shows the bar well before a
late x-region does, at real, measured points in time on a real render) -- an objective check of the one thing
this element type is actually for, the same standard ADR-11/ADR-12's corner-placement checks hold `bug`/`chapter`
to.

Verified end-to-end the same way as ADR-11/ADR-12: `video-production-agent`'s pinned `check_contract()`, and the
ecosystem registry's `validate_provides_entry()`, both still pass with `progress` added (see `CLAUDE.md`'s
reproduction recipe).

## ADR-14: `countdown` is implemented; its built-in animation is `"builtin_pulse"`, a new, honest label

**Decision**: `countdown` (big centered numbers counting down from `count_from` to 0 across the element's own
`start`/`end` window, `ffmpeg-skill/graphics --template countdown`) is implemented and removed from
`UNSUPPORTED_ELEMENT_TYPES` -- the fourth and, per ADR-8, last of `ffmpeg-skill/graphics`'s extra templates to be
implemented here. Parameters: `count_from` (optional, default 5, bounded `[1, 60]`) and `primary_color`
(optional); no `title`, no `position` (always centered) -- `graphics.py`'s countdown branch never reads
`--title`/`--text-color`/`--position` at all. Its capability id is `motion_graphics.countdown` (provisional, same
reasoning as the other three, ADR-11).

**Why `count_from` is bounded `[1, 60]`**: `graphics.py` itself places no bound on `--from` (`type=int` only);
`n=0` degenerates to a single static digit for the whole window (not a crash, but not really a "countdown"
either), and an unbounded `n` would let a request make this Skill build an arbitrarily long chain of per-digit
`drawtext` filters -- the same class of concern `MAX_ELEMENTS` already bounds for the request as a whole, just
at the single-element level here. `60` is a generous ceiling for any real countdown use (a full minute, one
digit per second) while still being a fixed, auditable bound rather than "whatever an argparse `int` allows".

**Why the animation is `"builtin_pulse"`, a value that didn't exist before this PR**: `graphics.py` gives each
digit its own alpha curve, `1-0.15*min(1,(t-ks)/(seg*0.5))` -- a brief opacity dip at the start of its own
segment, fixed and not exposed by any CLI flag. This is a real, distinct built-in animation: not `title`/`bug`/
`chapter`'s `fade` (a smooth in/out over the whole element), and not `progress`'s total absence of one (`"none"`,
ADR-13). Folding it into either existing label would have been factually wrong about what the renderer actually
does; introducing `"builtin_pulse"` costs nothing in `check_contract()` terms (that check never inspects an
element type's `animation` value at all, only `_animation()`'s own `!= "configurable"` gate, which treats every
non-configurable value identically) but keeps the contract honest about what `doctor`/an agent would actually see
if it played the output back.

Verified end-to-end the same way as ADR-11/ADR-12/ADR-13: `video-production-agent`'s pinned `check_contract()`,
and the ecosystem registry's `validate_provides_entry()`, both still pass with `countdown` added (see
`CLAUDE.md`'s reproduction recipe). After this PR, `shape` (ADR-8) was the only element type from the original
design brief's full list still unimplemented (ADR-8 was later corrected: that is a design question here, not an
upstream gap).

## ADR-15: `video_overlay` is implemented; its animation is `"none"`, not `"configurable"`, and it gets its own Capability id

**Decision**: `video_overlay` (a second video composited as a picture-in-picture layer, with optional chroma-key
(green-screen) removal, `ffmpeg-skill/overlay --video`/`--chromakey*`) is implemented as a new element type. Its
typed parameters mirror `image_overlay`'s position/margin/scale/opacity model almost exactly (`video_path` instead
of `image_path`; the same 9-way `position` type, not `bug`/`chapter`'s corner-only enum) plus three new ones:
`chromakey` (a `color`, optional), `chromakey_similarity` and `chromakey_blend` (both `number`, optional, bounded
to the same ranges `ffmpeg-skill/overlay` itself validates). Its `animation` is `"none"`, and its Capability id is
its own, `motion_graphics.video_overlay` (not shared with `text_overlay`/`image_overlay`'s `motion_graphics.overlay`).

**Why this closes issue #10 item 2**: `ffmpeg-skill` 0.11.0 shipped `overlay.py --video` (position/scale/opacity,
same knobs as `--image`) and `--chromakey`/`--chromakey-similarity`/`--chromakey-blend`, but this Skill's adapter
only ever called the `--image`/`--text` branches — a capability ownership gap this Skill's own README already
claims as its territory (titles, lower-thirds, overlays, watermarks; webcam/screen-recording PiP and green-screen
title sequences are motion-graphics work, not video-editing's cut/trim job).

**Why the animation is `"none"`, not `"configurable"`**: reading `ffmpeg-skill/overlay.py`'s `--video` branch line
by line (not assumed to mirror `--image` by analogy) shows it never references `args.fade`, `alpha_expr`, or any
fade filter term at all — only the `--image` and `--text` branches do. Exposing a configurable `fade` here would be
exactly the kind of dishonest metadata ADR-12 already ruled out for `chapter`'s `text_color`: a parameter that
silently has zero effect on the rendered output. `test_argv_for_video_overlay_never_emits_fade` and
`test_video_overlay_does_not_accept_configurable_animation` in `tests/test_unit.py` pin this down.

**Why its own Capability id, not `motion_graphics.overlay`**: that matrix already treats `text_overlay`/
`image_overlay` as one capability ("free-form text, image/logo overlay") because they are the same kind of thing
composited two different ways. A video-on-video PiP/chroma-key layer is a materially different capability, not a
third variant of "free-form text, image/logo overlay" — same reasoning `bug`/`chapter`/`progress`/`countdown`
already applied when each got its own id (ADR-11). `motion_graphics.video_overlay` is this repository's own
provisional choice, same status as those four (ADR-10).

**Why no fixed image-extension-style whitelist for `video_path`**: `image_overlay.parameters.image_path` is
checked against a narrow, honest extension list (`executor.IMAGE_EXTENSIONS`, PNG/JPG only) because that
genuinely covers the vast majority of still-image overlay assets. A PiP layer's own container can legitimately be
almost anything `ffmpeg-skill/overlay --video` itself accepts (mp4/mov/mkv/webm/...) — there is no similarly
narrow, honest list to enforce here without either rejecting valid inputs or inventing an arbitrary one (ADR-12:
never guess). Instead `Executor.response()` resolves and probes `video_path` up front, alongside every other
asset/font (the existing "a missing asset must fail before anything renders" pass), and requires the probed result
to actually have a video stream — the same real check `ffmpeg-skill/overlay --video` makes itself, just performed
early enough to fail before any stage renders rather than mid-pipeline.

**Required capabilities include `filter:chromakey`, unconditionally**: `chromakey` is optional per element
instance, but `required_capabilities` is the union of everything any parameter combination of a type could need
(the same convention `filter:colorchannelmixer` already follows for `image_overlay`, needed only when
`opacity < 1`), not "always exercised". Unlike `filter:overlay`/`filter:scale`/`filter:colorchannelmixer`
(never named by any `ffmpeg-skill` tool's own required/optional capability list, so `doctor` can only ever report
them `"unknown"` — see the regression test for this in `test_unit.py`), `ffmpeg-skill/overlay`'s own contract
*does* declare `filter:chromakey` as an optional capability (`"when": "--chromakey"`), so `ffmpeg-skill doctor`
actually probes for it — `doctor.CORE_CAPABILITIES` gained `filter:chromakey` so this Skill's own `doctor` reports
real `supported`/`unsupported` for it instead of falling through to `"unknown"` by omission.

## ADR-16: `document.options.audio_stream` selects the source's audio track for every stage

**Decision**: `document.options.audio_stream` (optional integer, bounded `[0, 63]`) is threaded through
`executor._argv()` to `--audio-stream` on every `graphics`/`overlay` invocation in the pipeline, and included in
each stage's identity hash. Omitted entirely (no `--audio-stream` flag at all) when not given, which is exactly
the previous behaviour (both tools default to track 0).

**Why closes issue #10 item 3**: `ffmpeg-skill` 0.12.0 added `--audio-stream N` to exactly the two tools this
Skill delegates to, but neither `FLAGS_USED` nor `executor._argv()` ever emitted it — a multi-audio-track source
(dubbed languages, M&E stems) silently got track 0 with no way to select otherwise.

**Why a document-level option, not a per-element parameter**: there is only ever one source video per document
(`document.video.path`) — every stage in the pipeline reads from either that source or the previous stage's own
output, and `ffmpeg-skill/graphics`/`overlay` both apply `--audio-stream` against whatever their own `-i` input
actually is. A per-element `audio_stream` would let a caller ask for two different tracks of the *same* source
across two elements, which has no coherent meaning (the final output has exactly one audio track); a single,
document-wide choice matches `crf`/`preset`'s existing shape and the real constraint.

**Why bounded `[0, 63]` here and not validated against the actual track count**: unlike `crf`/`preset` (whose
valid range is fixed and known in advance), whether a given value is valid depends on how many audio streams the
*real* input actually has — knowable only by probing it, which `model.parse_request()` deliberately never does
(no file-system access at the request-parsing layer). The bound here only catches an integer typo structurally;
`ffmpeg-skill/{graphics,overlay}` both already `die` with a clear message when `--audio-stream` exceeds the real
input's track count, so an out-of-range value for the real input surfaces as a real `TOOL_ERROR` from the delegate
tool itself, not a guess made here (ADR-12). `63` is a generous ceiling in the same spirit as `countdown.count_from`'s
`[1, 60]` (ADR-14) — no real container carries anywhere near this many audio tracks.

## ADR-17: `dropped_non_av_streams` is read per stage and surfaced, never silently discarded

**Decision**: `adapter.ToolRun` gains a `dropped_non_av_streams: Optional[bool]` field, populated from each tool
response when the field is present and a real `bool` (`None` otherwise — an older `ffmpeg-skill` or a tool that
never reports it is not misrepresented as `false`). `executor.StageResult` carries the same field through to
`to_dict()`, included only when not `None`; `Executor.response()` adds one `warnings[]` entry per stage where it
was `true`.

**Why**: `ffmpeg-skill` 0.12.1 added `dropped_non_av_streams` to `graphics.py`/`overlay.py`'s `--json` response —
`true` only when that tool's own subtitle/data-stream preservation attempt failed and it fell back to a
video+audio-only re-encode for that invocation, silently losing the source's subtitle/data stream(s) for that
stage. `adapter.FfmpegSkill.run_tool()` already captured the full response dict, but `executor.py` only ever read
`run.commands` from it — the signal reached this process and was then thrown away. Contradicts this Skill's own
stated philosophy (ADR-12: "never guess, never silently repair, never claim support that isn't backed by a real
renderer") in the specific direction of never claiming a *loss* did not happen, just as much as never claiming a
capability exists that doesn't.

**Why per-operation AND top-level, not just one or the other**: `operations[].dropped_non_av_streams` answers
"which stage, specifically" (useful for a multi-element pipeline where only one stage's own subtitle preservation
failed); the top-level `warnings[]` entry is what a caller reading only the top level of the response — the same
level `ok`/`status`/`output` live at — would actually see without inspecting every operation. Neither one alone
matches how the rest of this response is already shaped (`operations[]` is per-stage detail; `warnings[]` already
existed as the top-level catch-all, previously always empty).

**Why `false` is never itself a warning**: only an actual, observed loss (`true`) is worth surfacing — reporting
`dropped_non_av_streams: false` as a warning on every single render would train a caller to ignore `warnings[]`
altogether, the opposite of what a warning is for. `test_dropped_non_av_streams_false_is_not_reported_as_a_warning`
in `tests/test_unit.py` pins this down.

## ADR-18: no ffmpeg-skill version window; what the located checkout can do is detected

**Decision**: `adapter.FfmpegSkill.info()` no longer compares ffmpeg-skill's version number with a window
(`SUPPORTED_MIN = 0.12.1`, `SUPPORTED_MAX_EXCLUSIVE = 1.0.0` are gone) and no longer refuses a `contract_version`
other than `"1.0"` (it is reported). Instead it reads the flags each tool takes — from `scripts/_contract.py --json
--static`, then `_contract.py --json`, then `scripts/contract.py --json`, and finally each tool's own `--help` — and
`adapter.check_tools()` decides:

- `adapter.REQUIRED_FLAGS` must all be present (they are what `executor._argv()` emits unconditionally); a missing
  one is still a `TOOL_ERROR` naming the flag. Together they imply ffmpeg-skill >= 0.12.0, so that is the effective
  floor, but it is detected, never computed from a version string.
- `adapter.FLAG_ALTERNATIVES`: the encoder-quality flag is `--quality` when offered (ffmpeg-skill 1.10+; 2.0 removed
  `--crf` from `graphics`/`overlay`), otherwise `--crf`. Same CRF scale and default either way, so
  `document.options.crf` keeps its meaning.
- `adapter.OPTIONAL_FLAGS`: `--overwrite` is passed when offered (ffmpeg-skill 1.10+ refuses to replace an existing
  output without it; older releases reject the flag). This skill's own guard (`document.output.overwrite`, checked
  before anything renders) is the consent; stale intermediates are deleted before their stage runs.
- `dropped_non_av_streams` (0.12.1) is a response field: read when present, omitted when absent (ADR-17), so it
  needs no gate.
- `overlay`'s colour flags get a `0x` prefix on a bare `RRGGBB` (`executor._overlay_color`): ffmpeg-skill 2.x
  validates them and accepts hex only as `0xRRGGBB`/`#RRGGBB`; older releases hand the value to ffmpeg, which reads
  `0xRRGGBB` as the same colour.
- A checkout without `_contract.py doctor` gets `unknown` (not `unsupported`) for ffmpeg/filter capabilities.

`doctor --json` reports what was detected under `checks.ffmpeg_skill.detected` (`source`, `encoder_quality_flag`,
`overwrite_flag`, `common_layout`, `removed`). The contract keeps `ffmpeg_skill.version_window` as an object (a
downstream adapter checks its shape) with both bounds `null`, and adds `compatibility`, `required_flags`,
`flag_alternatives` and `optional_flags`.

**Why**: the upper bound refused every ffmpeg-skill release from 1.0.0 on ("ffmpeg-skill 2.10.3 is outside the
supported window [0.12.1, 1.0.0)") even though the only real breaking changes for this skill were the `--crf`
rename, the `--overwrite` requirement and the stricter colour validation, all handled above. A version number says
nothing about which flags exist; the contract does. CI runs the suite against ffmpeg-skill `main` on every push and
daily, and against the oldest verified commit (0.12.5), so both ends of the detected range stay exercised.
`tests/test_compat.py` pins the detection against fake 0.x, 1.10-1.x, 2.x, future and contract-less checkouts.

## ADR-19: `sticker`, `hook`, `meme` and `document.options.platform`; templates and flags newer than 0.12.5 are detected, not assumed

**Decision**: three more `ffmpeg-skill/graphics` templates become element types, and one new document option is added.

- **`sticker`** (`--template sticker`): `text` (required), `position` (the same four-corner closed vocabulary as `bug`/`chapter`,
  default `top-right`) and `primary_color` (the chip). No `text_color`: graphics.py draws the chip's text in the brand
  background colour and never reads `--text-color` for this template (the ADR-12 reasoning for `chapter`). Animation
  `"builtin_pop"`: the chip fades up while rising 0.25 s, and fades out over the last 0.3 s.
- **`hook`** (`--template hook`): `title` (required), `text_color`, `primary_color`. A full-width band with the title, and a
  thin bar along the top that empties across the card's window. The template has its own `--duration` (how long the card
  stays up from `--start`, default 3 s); this skill sends `end - start`, the one length it knows, so the card and its bar
  span exactly the element's window and a 5 s element is not silently cut to 3 s. Animation `"none"`, as `progress` (ADR-13): the
  bar is driven by the timeline, and the band and title never fade.
- **`meme`** (`--template meme`): `top` and `bottom`, **at least one** required. That cross-field rule is a new
  `at_least_one_of` entry in `ELEMENT_TYPES`, enforced in `_element()` and published in the contract as `constraints`.
  Colours, size and position are fixed by the template, so none are exposed. Animation `"none"`.
- **`document.options.platform`**: one of `PLATFORM_NAMES` (`broadcast`, `facebook`, `instagram`, `linkedin`, `podcast`,
  `reels`, `shorts`, `tiktok`, `twitter`, `youtube`, `youtube-shorts`), sent as `--platform` to every `graphics` and `overlay`
  stage. ffmpeg-skill then takes each edge's margin from that destination's safe zone (`broadcast` is 5 % on every edge;
  a top-left logo clears TikTok's status bar). One value per document, like `audio_stream`: there is one output, so one
  destination. Aliases (`fb`, `ig`, `x`, `yt`, `yt-shorts`) are not accepted, so a destination has one spelling, and nor is
  `custom` ("no safe zone"), which is the same as leaving the option out. Included in the stage identity.

**Margins under `platform`**: ffmpeg-skill applies the safe zone only when no margin is given. `graphics` templates never
receive a `--margin` from this skill, so they follow the platform directly. The overlay element types had a materialised
default (`margin: 24`) that was always sent, which would have made the option do nothing for them; so under
`options.platform` an omitted `margin` is left absent (`"platform_replaces_default"` in the parameter table) and no
`--margin` is sent, while a `margin` the request gives is sent. Without `options.platform` nothing changes: the default is still
materialised, so existing documents keep their parameters and identities. Observed on ffmpeg-skill 2.10.8: `overlay.py` tells
"given" from "not given" by comparing `--margin` with its own default (24), so an explicit `margin: 24` still gets the safe
zone. That is upstream behaviour and is stated in the contract (`platforms.effect`) rather than hidden or pinned by a test.

**These need ffmpeg-skill newer than 0.12.5** (they arrived together in ffmpeg-skill's delivery-templates change, #224), and 0.12.5 is the
oldest checkout this skill is verified against, so they are *detected*, as ADR-18 does for `--quality` and `--overwrite`:

- `adapter.TEMPLATE_FLAGS` names the extra flags each template needs (`text`; `duration`; `top`+`bottom`).
  `check_tools()` records `template_support[name]`: `True` when the name is in the checkout's `--template` choices and its flags
  exist, `False` when either is missing, `None` when the choices cannot be read. The choices come from the contract's `enum`, or
  from `--help` (`flags_from_help` now reads `--template {a,b}` and `--platform {a,b}`).
- `--platform` is an `OPTIONAL_FLAGS` entry; `check_tools()` records `platform_flag` and `platforms` per tool.
- None of this is a compatibility *problem*: an old checkout stays usable for every other element type, so `info.supported` is unchanged.
- Each new element type lists a `graphics-template:<name>` required capability, which `doctor` derives from `template_support`, so on an
  old checkout `doctor` reports `sticker`/`hook`/`meme` `unsupported` and the overall status `degraded`.
- `Executor._check_checkout()` runs for `run`, `plan` and `run --dry-run`, before anything renders. A request for an element type whose
  template is `False`, or for `options.platform` when the checkout has no `--platform` flag (or not that destination), is a `TOOL_ERROR`
  with `retryable: false` and `details.reason` `ffmpeg_skill_lacks_template` / `ffmpeg_skill_lacks_platform_flag` /
  `ffmpeg_skill_lacks_platform`. A template whose support is `None` is attempted, not refused. Refusing up front matters because
  the alternative is a stage failing inside ffmpeg-skill after earlier stages already rendered, with an argparse message.

**Capability ids**: `motion_graphics.{sticker,hook,meme}`, this repository's own provisional choices like ADR-11..15's, to reconcile
if the OS registry assigns others.

**Verification**:

- `tests/test_templates_platform.py` (request validation, argv, detection against synthetic contracts/`--help`, the up-front
  refusal with a fake checkout that records every call, doctor and contract) and real-media tests in `tests/test_integration.py`:
  crop windows measured on the fixture, drawn windows 40-116 mean |luma| from the source and control windows under 1. They assert what
  the checkout under test can do, so the 0.12.5 CI job checks the refusal instead of skipping.
- Full suite 397 passed against ffmpeg-skill 2.10.8 and against 0.12.5 (`87c84f2`); on 0.12.5 `doctor` reports `hook`, `meme`, `sticker`
  unsupported and `degraded`.
- `video-production-agent`'s pinned `check_contract()`: `[]`. `contract_drift()` gains exactly `element_types hook/meme/sticker: installed
  but not pinned`, additive. (Its `RealSkillTests::test_real` asserts zero drift and already failed on unmodified `main` for three older
  drift entries, `tools`, `ffmpeg_skill` and `request`; this change does not add a failure.)


## ADR-20: template colours are converted to RRGGBB before ffmpeg-skill, `@alpha` on them is refused, and the contract says so per parameter

**Problem** (found by video-production-agent's ADR-064, measured on the real Skills): every colour parameter was typed `color`
(model `COLOR_RE`: a name or bare `RRGGBB`, optionally `@alpha`), and this skill passed it unchanged. That is true of the overlay
element types: `ffmpeg-skill/overlay` hands its colour flags to ffmpeg's own parser (names, `0xRRGGBB`, `@alpha`). It was false for
every template element (`title`, `lower_third`, `bug`, `chapter`, `progress`, `countdown`, `sticker`, `hook`; `meme` has no colour
parameter): `ffmpeg-skill/graphics` reads `--primary`/`--text-color` through `_common` `color_hex`, which strips `#`/`0x` and
requires exactly six characters ("colour must be RRGGBB"), then builds `0x<value>@<template alpha>` itself. Read in ffmpeg-skill 2.21.0
(`scripts/_common/color.py`) and in 0.12.5 (`scripts/_common.py`), identical. So `primary_color: "navy"` or `"red@0.5"` validated here
and failed inside the render (`TOOL_ERROR`, after earlier stages had already rendered), and a six-letter name (`orange`) got past
`color_hex` only to fail in ffmpeg as `0xORANGE`. `graphics.py` has no opacity flag for these colours (its alphas are fixed per
template: the chapter chip 0.9, the sticker plate 0.95, ...).

**Decision**:

- **Names are converted, before ffmpeg-skill sees them** (`colors.template_color`, called by `executor._argv` for `--primary` and
  `--text-color`). The table (`colors.NAMED_COLORS`) is FFmpeg's own colour-name table (libavutil `parseutils.c`, the 140 CSS/X11
  names `ffmpeg -colors` prints), lower-case keys, matched case-insensitively as ffmpeg matches them. It is FFmpeg's table and not a
  smaller one of our own so that a name means the same `RRGGBB` on a template element (converted here) as on an overlay element (where
  ffmpeg resolves it): `navy` is `000080` everywhere. It is fixed in the source, not read from the installed ffmpeg at run time, so the
  same request always produces the same argv; `tests/test_colors.py` checks it against the installed ffmpeg instead. A hex value is sent
  as given (unchanged argv for every request that already worked). The request's own value stays in the stage's `parameters` and in its
  identity: the conversion is a fixed function of it.
- **`@alpha` on a template colour is refused, never sent and never dropped.** There is no opacity parameter on the template to map it
  to, sending it fails inside the render, and stripping it would render an opaque colour the caller did not ask for. `model._color`
  refuses it at validation (so `validate`, `plan` and `run` all refuse before anything renders) as `UNSUPPORTED_OPERATION`, with
  `details` `{field, element_id, element_type, value, reason: "color_alpha_not_supported"}` and the element id in the message.
- **The contract tells the truth per parameter.** Each template colour parameter's schema gains `"alpha": false` and a `description`
  (`model._template_color()`; `contract._param_schema` now publishes `alpha`). Overlay colour parameters are unchanged and have no
  `alpha` key: they take `@alpha`. A new top-level `colors` object publishes the table (`named`), the accepted forms, the rule "`@alpha`
  unless the schema says `alpha: false`", and what each delegate takes. The type stays `color`: a new parameter type would break
  video-production-agent's `check_contract()` outright (its fixed `PARAMETER_TYPES`, ADR-11).
- **A name not in the table is refused for every element type** (`INVALID_REQUEST`, `details.reason: "unknown_color_name"`), overlay
  elements included. On an overlay it used to reach ffmpeg and fail there (`notacolour`), or, for `random` (and `bikeshed`), which ffmpeg
  does accept, render a different colour on every run in a skill that claims deterministic output. No name that rendered before is
  refused now except those two.

**Not a contract-version change.** `contract_version` stays `1` and no field is removed, renamed or retyped: `alpha` and `description`
are new keys in existing parameter schemas, `colors` is a new top-level key. What the contract accepted but could never render (a name
or `@alpha` on a template colour) now renders (names) or is refused up front with the reason (`@alpha`), instead of failing mid-render.

**Downstream (video-production-agent)**: `check_contract()` stays `[]`. But its drift gate compares each pinned element type's
`parameters` exactly, and that comparison is in its fatal subset (`contract_breaking_drift`, `DRIFT_ELEMENT_KEYS` includes `parameters`),
so the eight template element types each report `element_types <type>.parameters` drift and the agent's resolver marks motion-graphics
`MISSING` until it re-pins its contract snapshot (`contract_0.2.3.json` today). The new top-level `colors` key is not in its
`DRIFT_KEYS` and is not reported. After re-pinning, the agent can drop its own narrowing to bare `RRGGBB` for template elements
(`finishing.py` `MOTION_TEMPLATE_COLOR_RE`, ADR-064): accept a name from `colors.named` there too, and refuse `@alpha` wherever a
parameter's schema says `alpha: false` rather than by engine tool name. That is the agent's change to make, in its repository.

**Verification**:

- Written first and failing on `main` (10 of the 11 new integration tests: `colour must be RRGGBB, got 'red'`, and `0xORANGE` for the
  chapter): `tests/test_integration.py::test_template_colour_names_render_as_their_rrggbb` renders each of the eight element types twice,
  with colour names and with the `RRGGBB` they stand for, and requires the two outputs to match (mean |luma| difference under 0.5 over
  the whole frame at three times) and the frame to differ from the source; `test_a_template_colour_name_actually_changes_the_colour`
  (a `yellow` and a `blue` progress bar differ by over 50); `test_template_colour_alpha_is_refused_before_anything_renders` (the error
  names the element, no output directory is created). The overlay case (`Yellow`, `navy@0.5`) already passed and still does.
- `tests/test_colors.py` (64): the table equals the installed `ffmpeg -colors`; every template colour parameter sends a name as its
  `RRGGBB` and hex unchanged; `@alpha` refused on all 11 template colour parameters with the exact `details`; overlay colours still take
  names and `@alpha`, unchanged in argv; unknown names refused; the CLI's `validate` returns the structured error; the contract's
  per-parameter `alpha: false` and its `colors` table.
- Full suite 473 passed against ffmpeg-skill 2.21.0 (`main`) and against 0.12.5 (`87c84f2`, where `sticker`/`hook` take the documented
  refusal path).

## ADR-21: the version lives only in pyproject.toml; installed copies read it through importlib.metadata

**Problem**: #28 made `motion_graphics.VERSION` read this checkout's `pyproject.toml` (the only file `release.yml` bumps) instead
of a hard-coded `"0.1.0"`, but the installed-copy fallback globbed `motion_graphics_skill-*.dist-info/METADATA` over `sys.path`
itself. That takes the first match in path order and, inside one directory, in *lexicographic* order, so two leftover
dist-info directories report the wrong one (`0.10.0` sorts before `0.9.0`), and it does not see metadata importers other than plain
directories. Nothing asserted that the contract equals `pyproject.toml`, only that it equals `VERSION`, and nothing proved that the
release workflow's bump moves every reported version.

**Decision**:

- **One source: `pyproject.toml`.** `_version()` reads the `version` line of this checkout's `pyproject.toml` (only if its `name` is
  `motion-graphics-skill`) when running from source, which includes an editable install whose recorded metadata goes stale on the
  next bump. Otherwise it asks `importlib.metadata.version("motion-graphics-skill")`, i.e. the installed wheel's metadata, built from
  that same file. If neither exists it reports `0.0.0+unknown`, never a plausible but wrong number. This is the same rule, in the same
  shape, as qc-skill (its ADR-020); subtitle-skill and thumbnail-skill take the same shape in their own roadmap step 1.
- **The release bump stays one write.** `.github/scripts/bump_version.py` still rewrites only `pyproject.toml`; after writing it imports
  the package from `src/` and fails the release (before anything is committed or tagged) unless `VERSION`, the contract's `version` and
  its tool spec's `version` all equal `NEW_VERSION`. This repository commits no contract snapshot, so there is nothing to regenerate.
- **Not chosen: have the release also bump a constant** (audio-production-skill's `bump_version_files.sh` writes both
  `pyproject.toml` and `VERSION = "..."`). Two copies stay correct only while a second regex write keeps matching; one copy cannot drift.
- **Guarded by tests** (`tests/test_version_source.py`): `VERSION`, `skill_contract()["version"]`, every tool spec's `version` and the
  CLI's `contract --json` / `skill --json` / `--version` equal `pyproject.toml`; `bump_version.py` run on a copy of the checkout moves all
  of them; a copy without `pyproject.toml` reads a dist-info's `Version`, and with none reports `0.0.0+unknown`.

**Effect on callers**: none. `contract --json` is byte-identical before and after (it already reported `0.2.5`); `contract_version` and
`dependencies` are unchanged. video-production-agent gates on `SUPPORTED_SKILL_VERSIONS = ("0.1.", "0.2.")`, so this ships as a patch
release (no `feature` label) to stay inside it.

## ADR-22: `shape` is one stage with two ffmpeg-skill calls; the generated clip is a derived input with its own identity

**Decision**: `shape` (a solid-colour rectangle) is implemented as **one stage per element, as before**. Before its
overlay call, the stage makes one extra call: `ffmpeg-skill/background` generates the rectangle as a silent,
exact-size, solid-colour clip lasting until the element's `end`. `ffmpeg-skill/overlay --video` then composites that
clip in the element's window, with the element's `position`, `margin` and `opacity`, exactly as it composites a
`video_overlay` layer. Both are typed calls, so no filter string is built (ADR-1). The clip is a **derived input**,
not a stage:
- *Identity:* `stable_hash` of the skill version, the tool versions, the generator name, the clip parameters (width,
  height, colour as RRGGBB, duration) and the encoder settings (`crf`, `preset`). It contains no path and no element id,
  so the same rectangle placed elsewhere has the same clip identity (ADR-6).
- *Stage identity:* the stage's `parameters` carry `clip: <clip identity>`. A change to the rectangle changes the
  stage identity and invalidates every later stage, as any parameter change does. The clip identity is computed
  before the clip exists, so a reused stage never renders its clip.
- *Cache:* the clip lives in the document's work dir (`.motion-graphics/<document_id>/shape-<identity16>.<ext>`) with a
  manifest, and is reused when the manifest and sha256 match, like a non-final stage (ADR-5). A document with a shape
  gets the work dir even when it has one element. The requested output itself is still always rendered and
  re-validated (ADR-5).
- *Provenance:* the stage's `StageResult` keeps `tool: ffmpeg-skill/overlay` and gains `derived`: `[{tool:
  ffmpeg-skill/background, operation_id, status (rendered|reused), output_hash, parameters, seconds,
  tool_commands_observed}]`. A reused stage has no `derived`, because nothing ran.
- *Validation:* the clip is probed after the call. It must be exactly the requested width x height, and at least as
  long as the element's end (within the duration tolerance). Otherwise it is `VALIDATION_ERROR` and the partial clip
  is removed.

**Why one stage with a derived input, not two stages**: a stage is "one full-frame pass over the previous stage's
video" (ADR-4/ADR-5), and its output is the next stage's input. The rectangle clip is not a pass over the video; it is
an asset, like `image_overlay`'s PNG, that happens to be generated rather than supplied. Two stages would put a
non-video-chain artifact into the chain, break the stage index <-> element correspondence the timeline, response and
the agent's operation list rely on, and make "the last stage writes the requested output" depend on the element type.
As a derived input it reuses what assets already have: identity by content, not path (ADR-6), and resolution before
rendering. It also adds only what an asset lacks: a manifest so it is not regenerated.

**Why `background` is an optional tool, not a fourth required one**: `TOOLS_USED` decides which checkouts are usable at
all (`locate`, ADR-18). `background.py` arrived in ffmpeg-skill 0.11.0 and only `shape` needs it, so it is detected
like a graphics template (ADR-19): `adapter.GENERATOR_TOOLS` lists its required flags (`output`, `duration`, `width`,
`height`, `color`, `json`), and `check_tools` reports `generator_support`. doctor reports
`ffmpeg-skill-tool:background` supported or unsupported, and `shape` is unsupported without it. A request with a
shape on such a checkout is refused before anything renders (`TOOL_ERROR`, `details.reason: ffmpeg_skill_lacks_tool`,
not retryable). `--quality`|`--crf`, `--preset` and `--overwrite` are passed when the checkout has them. The script
allowlist admits exactly `TOOLS_USED` plus `GENERATOR_TOOLS`.

**Parameters**: `width` and `height` are integers 2..7680 and must be even (`multiple_of: 2`), because `background.py`
refuses odd sizes (4:2:0 chroma); an odd size is refused up front instead. `color` is opaque: a name is converted to
RRGGBB from the fixed table (ADR-20) and sent as `0xRRGGBB`. `@alpha` is refused (`alpha: false`), because the
generated clip is 4:2:0 video with no alpha; transparency is `opacity` (overlay's colorchannelmixer). `position`
defaults to `center`; `margin` behaves as on the other overlays, including the platform safe zone. The element's
`animation` is `"none"`: `overlay.py`'s `--video` branch has no fade (ADR-15). The clip lasts until the element's
`end`, from 0: `overlay.py --video` without `--place` plays the layer from the start of the video, and its `enable`
window shows it only in [start, end].

**Not offered**: rounded corners, a border, rotation and gradients. `background.py --gradient` exists, but a gradient
rectangle was not needed and is a separate parameter design. None of these may be built from a raw filter (ADR-1).

**Consumers**: the contract gains an element type (`shape`, with a new `generator` key and a `multiple_of` schema key)
and a Capability id `motion_graphics.shape`. `unsupported_element_types` is now `[]`. `ffmpeg_skill.generator_tools`,
`dependencies[].tools` and the tool's `delegates_to` name `background`. Also changed: `execution.executables` (a
second entry for `background.py`), `provenance.per_operation` (`derived`) and `colors.delegates`
(`ffmpeg-skill/background`). video-production-agent's motion-graphics adapter counts `execution`, `provenance` and
`colors` as fatal drift, so it needs a re-pin (on the agent side, not here) before it treats this release as
available. `check_contract()` itself passes: every parameter type is one it knows, and `shape`'s tool is an
`ffmpeg-skill/` tool.

**Verified** on ffmpeg-skill 2.21.0 (main) and 0.12.5 (`87c84f2`, the oldest verified checkout, which already has
`background.py` with these flags). `tests/test_shape.py` renders a white 100x60 rectangle at the top-left in [1, 3] s
and compares it with the same render at opacity 0. That reference carries whatever colour handling ffmpeg-skill/overlay
applies to the whole picture, which differs between FFmpeg releases (a CI run showed it). Inside the rectangle, while it
is up, the picture is white; away from it and outside its window it is unchanged. The test also checks that opacity
0.5 changes the pixels less than an opaque rectangle, and that the clip is reused.

## ADR-23: ffmpeg-skill 3.0.0 is accepted (its `contract_version` 2.0); the Python 3.9 job tests the last 2.x

**Context.** ffmpeg-skill 3.0.0 (`1dc2f52`) declares `contract_version` 2.0 where every earlier release declared 1.0.
It also drops Python 3.9 and FFmpeg 5.x and changes `cut.py`'s defaults. The registry range `>=1.0 <2.0` therefore
excluded it. Per its CHANGELOG and `docs/contract.md` "What 3.0 changed", the 2.0 bump is for `cut.py`'s `precision`
/ `keyframe_snapped` meaning. This skill calls `probe`, `graphics`, `overlay` and `background`, never `cut`.
No flag in `REQUIRED_FLAGS` / `OPTIONAL_FLAGS` / `FLAG_ALTERNATIVES` was removed. The 5.x-only `drawtext` spellings
that 3.0 removed are internal to ffmpeg-skill.

**Decision.** `adapter.KNOWN_CONTRACT_VERSIONS = ("1.0", "2.0")`, and `dependencies[].version_range` becomes
`>=1.0 <3.0`. `ffmpeg_skill.contract_version` stays the oldest (1.0), so the `ffmpeg_skill` block keeps its shape
(the agent checks it). As before, the number is reported and never gated on (ADR-18).

**Python 3.9.** This skill keeps `requires-python >=3.9`. ffmpeg-skill 3.x does not support 3.9 (its doctor reports
`ok: false`), so the CI job on Python 3.9 runs the last 2.x, 2.24.1 (`a2c8433`), pinned by commit. A new job runs
3.0.0 (`1dc2f52`, pinned) on Python 3.11. The main jobs already ran 3.11 with FFmpeg ≥ 6.1.

**Verified.** The full suite (504 tests, real renders included) passes against 3.0.0 on Python 3.11 with
ffmpeg 6.1.1, and against 2.24.1 on Python 3.9. Before this change it already passed against 3.0.0: only the declared
range was wrong. `dependencies` changes, so video-production-agent sees the new range when it re-pins (agent side).

## ADR-24: named style presets fill optional parameters; a brand kit replaces their colours

**Context.** "In the company colours" or "news style" should not need every colour and font spelled out on every element.
Roadmap step 6 asks for named presets (swiss, minimal, neon, corporate, wafu, news) as typed bundles of parameters the
elements already have, resolved from a brand kit when one is given, with no new animation.

**Decision.** `styles.STYLE_PRESETS` is a fixed table. Each preset has four opaque colour roles (`primary`, `secondary`,
`background`, `text`) and typed settings: `font_id` (a `fonts.FONT_REGISTRY` key), `box`, `box_opacity`, `border_width`,
`margin` and `fade` (seconds or none). `styles.STYLE_TARGETS` maps, per element type, the parameters a preset may fill to a
role or a setting. Every target is an existing optional parameter of that type, and `animation` (a fade) is a target only for
`text_overlay` / `image_overlay`, the two types with a configurable fade. `meme` maps nothing: its look is fixed by the template.
- *Request:* `element.style` (a preset name), `document.options.style` (the preset for every element without its own), and
  `document.options.brand_kit` `{primary?, secondary?, background?, text?}` (RRGGBB or a colour name, no `@alpha`, because the
  graphics templates draw these colours opaque, ADR-20). Unknown names and fields are `INVALID_REQUEST`.
- *Precedence:* an explicit parameter > a brand kit role > the preset's role. A preset fills only the optional parameters the
  request left out. The filled values pass through the same validation as the caller's own, in `model._element`.
- *Safe zone:* with `options.platform`, a preset supplies no `margin`, because an omitted margin there is the destination's
  safe zone (ADR-19).
- *Fade:* a preset fade is added only when the element has no animation. A preset fade longer than half the element's window
  is left out and listed in `style.skipped`. Otherwise the caller could only avoid an error by writing an animation of their own.
- *Text box:* `box_color` is the background role at the preset's `box_opacity`, sent to ffmpeg-skill/overlay with `@alpha`,
  which it accepts. With `box: false` no box colour is filled.
- *Reporting:* each styled element carries `style {preset, brand_kit, applied: {parameter: preset|brand_kit}, skipped?}` in
  validate/plan output and in the run response's `timeline`. Identity is unchanged in kind: it hashes the resolved parameters.

**Why fill parameters rather than add new ones.** Nothing new reaches ffmpeg-skill, and nothing about an element type changes, so
the contract's element types are unchanged. A preset is a named default that a caller picks, not a design choice this skill makes.

**Consumers.** The contract gains a top-level `style_presets` block (presets, roles, targets, request fields, precedence) and three
optional request fields (`request.shape`). No element type, parameter type, `execution`, `provenance` or `colors` entry changes,
so video-production-agent's `check_contract()` passes and its fatal drift is unchanged; it uses presets only once it re-pins and
sends the new fields.

**Verified.** `tests/test_styles.py`: each preset is a contract entry whose values are typed and resolve for all 13 element types
(argv included); a preset plus a brand kit uses the kit's colours on the graphics templates and the overlays; the precedence, the
safe-zone rule and the skipped fade; and one real render of a styled document.

## ADR-25: `rendered_layer` places a pre-rendered alpha clip with ffmpeg-skill/overlay `--place`, one piece per segment

**Context.** Animation beyond a fade is not this skill's to build (ADR-1/ADR-2), and typed keyframes on ffmpeg-skill/overlay
are not available. Animated graphics are rendered elsewhere as clips with alpha. Roadmap step 7 asks to place such a clip on the
same timeline as the other elements, with its IN / LOOP / OUT segments, the loop repeated to the element's length.

**Decision.** A `rendered_layer` element type, one stage, one ffmpeg-skill/overlay call: `--video <clip>` plus one
`--place SRC_START-SRC_END@AT` per piece. `--place` (ffmpeg-skill 2.x) shows only that range of the layer from AT on the main
timeline and leaves the picture untouched elsewhere; it cannot be combined with `--start`/`--end`/`--fade`, so none of those is sent.
- *Segments:* `in_duration` (default 0) is the clip's first part, played at the element's start; `out_duration` (default 0) is
  its last part, ending at the element's end; the part between is the loop. With `loop: true` (default) the loop is repeated to
  fill the window, the last repeat cut short; with `loop: false` it plays once and is cut, and a window longer than it is
  `INVALID_TIME_RANGE`. No segments and `loop: true` loops the whole clip.
- *Arithmetic:* `layers.layer_placements` works in whole milliseconds, with the clip's probed duration floored, so consecutive
  pieces touch exactly (overlay refuses overlapping pieces) and no piece asks for a picture past the clip's end. In + out longer
  than the clip is `INVALID_REQUEST`, longer than the window `INVALID_TIME_RANGE`; a fill with no loop segment is `INVALID_REQUEST`.
  The number of pieces is bounded (`MAX_LAYER_PIECES` = 120), like `countdown.count_from` (ADR-14), because each is one trim and
  one overlay in the tool's filter graph.
- *Alpha:* the clip is probed before anything renders. Its pixel format must carry alpha (`yuva*`, `rgba`, `argb`, `gbrap`, ...);
  otherwise `INVALID_INPUT` (`layer_without_alpha`). A VP9 alpha WebM probes as `yuv420p`: its alpha is in side data that the
  decoder ffmpeg-skill/overlay uses drops (checked: it composites opaque), so it is refused, with ProRes 4444 / QuickTime Animation /
  PNG-in-MOV named as what works. An opaque clip is a `video_overlay`.
- *Checkout:* `--place` is an optional overlay flag (`OPTIONAL_FLAGS`), detected like the others (ADR-18). doctor reports
  `ffmpeg-skill-flag:overlay.place`; without it `rendered_layer` is unsupported and refused before rendering (`TOOL_ERROR`,
  `ffmpeg_skill_lacks_flag`, not retryable). 0.12.5 lacks it; 2.24.1, 3.0.0 and main have it.
- *Reporting and identity:* the stage's `parameters` carry `segments` {in, loop {source, repeats, last_cut}, out, pieces,
  layer_duration}; the plan entry carries the same. They are part of the stage identity together with the clip's sha256.
- *Other parameters:* `position` (default `center`), `margin` (platform safe zone as on the other overlays), `scale_width`,
  `scale_percent`, `opacity`. `animation` is `"none"`: the motion is the clip's.

**Not here.** A stinger between two clips is cut by video-editing-skill, not placed here.

**Consumers.** A new element type and Capability id (`motion_graphics.rendered_layer`); `place` in `ffmpeg_skill.optional_flags`
/ `flags_used`. No existing element type, parameter type, `execution`, `provenance` or `colors` entry changes, so the agent's
`check_contract()` passes and its fatal drift is unchanged; it gets the element type when it re-pins.

**Verified.** `tests/test_rendered_layer.py` renders a 3 s ProRes 4444 layer (opaque on its left half; IN red, LOOP green in four
0.5 s steps, OUT blue) with in 0.5 s and out 0.5 s for 6 s, and reads the frames back: red in the in, green in the loop with the
same phase 2 s apart and a later step one phase on, blue in the out, and the video unchanged under the transparent half. On a
checkout without `--place` the same test asserts the up-front refusal. Run against ffmpeg-skill 3.2.0 (main), 2.24.1 and 0.12.5.

## ADR-26: layer export is not built: no ffmpeg-skill tool can draw an element onto a transparent picture

*Superseded by ADR-30* (2026-11-07): ffmpeg-skill 3.2.3 has what this ADR asked for, and the layer export is built there.

**Context.** Roadmap step 8 asks for each element rendered alone on transparent, with the same timing, one file per element and a
manifest (element id, type, start, end, box), so the graphics can be rebuilt in an NLE, and checks it by compositing the layers over the
clean programme and comparing with the burned one within a stated PSNR. It needs alpha masters from ffmpeg-skill.

**What was checked** (ffmpeg-skill 3.2.0, `main` on 2026-11-06):
- `export.py` now has alpha masters (`--preset prores4444|prores4444xq|qtrle|vp9-alpha|hap-alpha`, `--alpha-mode`, and `key-fill`).
  They keep an alpha the *source* already has and refuse a source without one. They write masters; they do not make an alpha.
- `graphics.py`, `overlay.py` and `background.py` (the tools this skill draws with) take `--codec h264|hevc|av1|prores`, and `prores`
  there is 422 HQ. Each writes a picture with no alpha channel: they draw onto an input video, or (`background.py`) make an opaque colour
  or gradient clip. None takes a transparent canvas or keeps an alpha through to its output.
- So every element this skill can render comes out opaque. A per-element layer with alpha would need this skill to separate the graphic
  from its background itself (a difference or key matte built from filters), which ADR-1 forbids, and a chroma key would lose
  anti-aliased edges and any graphic in the key colour.

**Decision.** Step 8 stays open. Nothing is half-built: a manifest without layer files, or opaque "layers", would not let anyone rebuild
the graphics in an NLE. The rendered-layer element (ADR-25) already covers the opposite direction (placing alpha clips made elsewhere).

**What would unblock it (a request for ffmpeg-skill, not changed here):** a transparent canvas input for graphics/overlay (for example
`background.py` writing a fully transparent clip of a given size, rate and length in an alpha codec) and graphics/overlay keeping the
input's alpha through to an alpha output (`--codec prores4444` or `qtrle`), verified by reading the alpha back as `export.py` already
does. With that, each element is one more typed call on a transparent canvas of the programme's size and timing, the manifest's boxes
come from the same template layouts the renders use, and the PSNR check is an overlay of each layer over the clean programme.

## ADR-27: lower_third / title text fit: shrink to a stated minimum, then break at the language's break opportunities

**Context.** Roadmap step 9: a lower third for each of ten speakers from a CSV must fit long names and affiliations in any
language, never cutting the text, with regional line rules opt-in.

**Decision.** An element-level `fit` object on `lower_third` and `title` (refused on other types): `width` (the box in px the
template's text, with its inner padding, must stay within; required), `max_lines` (per text, default 2), `min_scale` (default
0.6), `profile` (opt-in, `ja-kinsoku`) and `lang` (a language tag, passed to ffmpeg-skill/graphics `--lang`). It is a separate
object, not new parameters, so the element types' parameter schemas are unchanged.
- *Search* (`textfit.fit`): scales from 1.0 down to `min_scale` in steps of 0.05 (graphics `--scale`), first one line per text,
  then up to `max_lines`; the first fit wins, so a text is shrunk before it is broken. If nothing fits, the smallest scale with as
  many lines as it takes is used, `fits: false` and a warning. A run with no break opportunity that is wider than the box at the
  smallest size is broken between characters (`forced_break`, warning). The text is never cut.
- *Width:* a per-character advance table in em, rounded up against common sans-serif and CJK faces (wide CJK/kana/Hangul 1.0,
  M/W/m/w 1.0, upper case and digits 0.8, Arabic/Hebrew 0.8, other letters 0.65, spaces 0.35, unknown scripts 1.0), plus the
  renderer's possible outline. A drawn line can be narrower than the estimate, not wider. The sizes are the template's
  (`TEMPLATE_LAYOUT`: lower third name 0.055, title line 0.038, padding 0.035 of the short side; title 0.11 and subtitle 0.045),
  the same in every checkout the fit is offered on (0.12.5's graphics.py through 3.2.0).
- *Breaks* (UAX #14, simplified): after spaces, hyphens and slashes; before and after ideographs, kana and Hangul; never before
  closing punctuation, a full stop, comma or iteration mark; never after opening punctuation; never inside a run of an alphabetic
  script. `ja-kinsoku` also makes small kana, the prolonged sound mark and the middle dot non-starters (UAX #14 does so only
  under strict breaking).
- *Direction:* from the first strong character; Arabic and Hebrew lines are reported `rtl`. Lines are passed in logical order and
  ffmpeg-skill's text renderer lays each out by its direction.
- *Execution:* the fit needs the frame size, so the executor computes it after probing, before anything renders. The fitted lines
  replace the texts in the argv (joined with line breaks) and `--scale` is sent. It needs graphics `--scale` and `--wrap` (1.16's
  multi-line label layout; on newer checkouts a label that already fits each line is left untouched by ffmpeg-skill's own wrap), and
  `--lang` when `fit.lang` is given; these are optional flags detected in the checkout, and a fit is refused before rendering without
  them (`TOOL_ERROR`, `ffmpeg_skill_lacks_flag`). 0.12.5 lacks `--wrap`.
- *Report:* `operations[].parameters.fit` (part of the identity) and the plan's `timeline[].fit_result`: scale, per text {lines,
  font_size, direction, widest_px}, pad, fits, overflow, forced_break, box_width, profile, lang.
- *CSV:* `motion-graphics lower-thirds <file.csv> --video V --output O --fit-width N` prints a validated request with one fitted
  lower third per row (columns `name`, `title`, `start`, `end`, `id`, `lang`, `profile`; rows without times are laid out one after
  another). It renders nothing.

**Not provided.** Phrase-level breaks from a dictionary or a model (for Japanese phrases, or Thai, which has no spaces): no such
dependency is added; only the rules above. On checkouts before ffmpeg-skill widened the lower-third bar to its text (3.0.0 and 2.24.1
draw a fixed bar of 62 % of the short side), a fitted text can extend past the bar; it still stays inside the box.

**Consumers.** The contract gains a top-level `text_fit` block and `elements[].fit` in `request.shape`; `scale`, `lang`, `wrap` join
`ffmpeg_skill.optional_flags.graphics`. No element type, parameter, `execution`, `provenance` or `colors` entry changes, so the
agent's `check_contract()` passes and its fatal drift is unchanged.

**Verified.** `tests/test_text_fit.py`: the width table, the break rules with and without the profile, the search, the request and
the CSV; and a render of `tests/fixtures/speakers.csv` (ten rows: English, Spanish, Arabic and Japanese, one 40-character
affiliation, two Japanese rows with `ja-kinsoku` and brackets) over a grey 640x360 video with a 300 px box. Every lower third's drawn
pixels span at most the box width, no fitted line of the kinsoku rows starts with closing punctuation or a small kana, the Arabic
rows are `rtl`, and the lines put together give back each text. Run against ffmpeg-skill 3.2.0 (main), 3.0.0 and 2.24.1; on 0.12.5
the same test asserts the up-front refusal.

## ADR-28: YouTube end-screen elements and card teasers are reserved regions; overlaps are reported (or refused), nothing is moved

**Context.** YouTube draws end-screen elements (the last 5-20 s) and card teasers (a few seconds from each card's time) over the
video, where the editor puts them in YouTube Studio. A title or a lower third under one is covered. Roadmap step 10 asks for those
regions as an input, every other element kept out of them at those times, and an overlapping graphic reported.

**Decision.** `document.options.reserved_regions` `{end_screen?, cards?, on_overlap?}`:
- `end_screen` `{duration? (5..20 s, default 20; the last seconds of the video), elements? | layout?}`. `elements` are the positions
  the editor sets (`{id?, x, y, width, height}` px, 1 to 4, YouTube's limit). Without them the stated default layout for the
  frame's aspect is used (`regions.DEFAULT_END_SCREENS`: 16:9 two videos and a subscribe element; 9:16 and 1:1 one video and a
  subscribe element; fractions of the frame), and the result names it so the editor can reproduce it in Studio.
- `cards` `[{time, duration? (default 5 s), region?, id?}]`, at most 5. Without `region` the stated top-right area is used.
- `on_overlap`: `report` (default) or `refuse`.

After probing, every element's box is compared with every region over the time both are on screen. Each overlap is in the response
(`reserved_regions.overlaps`: element, region with its source, time, both boxes, the intersection, precision) with one warning per
overlap, in `plan` as well as `run`. With `refuse`, any overlap is `INVALID_REQUEST` (`reserved_region_overlap`) before anything
renders. This skill never moves a graphic: where it goes is the caller's decision (it is "kept out" by the caller acting on the
report, or by `refuse`).

**Element boxes** (`regions.element_boxes`) are `exact` for a `shape`, and for an image, video or rendered layer of probed size at a
named or explicit position with its margin; `estimated` otherwise, from the template layouts (the sizes in ADR-27 and the chip, bar,
band and digit sizes of the other templates, with ffmpeg-skill's default 48 px margin) and the text-fit width table. A text fit's
chosen size and lines are used when the element has one. Under `options.platform` the safe-zone margins are not modelled, so a box
without an explicit margin is `estimated`.

**Unmeasured elements.** An image, video or rendered layer whose size could not be probed gets no box: it is left out of the check
and of a refusal (a whole-frame guess would refuse documents for no reason), listed in `reserved_regions.unmeasured`, and warned. When
both `scale_percent` and `scale_width` are given, the box uses `scale_percent`, as ffmpeg-skill/overlay does.

**Consumers.** A new top-level `reserved_regions` block in the contract and an optional request field; a `reserved_regions` key in the
run and plan responses only when the request asks for it, documented in `response.conditional` (the `run` / `plan` entries list the keys every response has; the plan's `warnings`
is one of them).
No element type, parameter, `execution`, `provenance` or `colors` entry changes, so the agent's `check_contract()` passes. Its pinned
`response` block differs, which video-production-agent counts as fatal drift: it treats this release as unavailable until it re-pins
(agent side).

**Verified.** `tests/test_reserved_regions.py`: a title under the default end screen during it and another title under a card
teaser at its time are both reported (a third element on screen at neither time is not); with end-screen positions given as input,
the check uses those positions (away: nothing; over the title: that region, source `input`); the default top-right card area catches
a plate there; `refuse` refuses before rendering; and the defaults, the request checks and the box arithmetic.

## ADR-29: brand themes: colours, font, logo and spacing in one file, several per request, one chosen, contrast checked

**Context.** A new roadmap step (added after step 10): a brand's colours (primary, secondary, background, text), font, logo and
spacing kept in one theme file (JSON) and applied at once to lower thirds, titles, end cards and the rest; several themes, switchable;
a warning for colour pairs with too little contrast.

**Decision.**
- *File* (`themes.parse_theme`, schema `motion-graphics/theme@1`): `colors` with all four roles (RRGGBB or a colour name, opaque);
  optional `font` (`font_id` or `font_file`), `logo` (`path`, `position`, `margin`, `scale_width`, `opacity`), `spacing.margin`,
  `base_style` (a style preset, ADR-24) and `name`. Relative paths are relative to the theme file; every path goes through PathPolicy.
  Unknown fields and the forbidden field names are refused (`INVALID_INPUT`, `bad_theme`).
- *Request:* `options.themes` maps names to theme files (1 to 16) and `options.theme` names the one to use (optional when there is
  one). Switching theme is changing that name; nothing else in the document changes. A theme gives the colours and the base style, so
  `options.style` and `options.brand_kit` are refused together with it. `validate` touches no files: it checks these two fields
  structurally and applies no theme. `plan` and `run` read the chosen file and parse the document again with it applied.
- *What it fills* (the preset targets, ADR-24): the role colours on every element type, `spacing.margin` on every margin target (not
  under `options.platform`), the font as `text_overlay`'s `font` and as the font of every graphics template (ffmpeg-skill/graphics
  `--font` / `--font-file`, which every checkout this skill runs against has; a font file is passed by name with the call's working
  directory set to its folder, as for text_overlay), and `base_style` for the settings the theme does not give. Precedence: an explicit
  parameter > the theme > its base style. Each element reports what came from where (`style.applied`: `theme` | `preset`).
- *Logo:* a new `logo` element type draws the active theme's logo through ffmpeg-skill/overlay `--image`; its position, margin, width
  and opacity default to the theme's logo settings. With no theme, or a theme without a logo, it is `INVALID_REQUEST`
  (`theme_without_logo`) before anything renders. It has no configurable fade: listing one would change the contract's `animations`
  block, which consumers pin; an `image_overlay` of the same file can fade. An end card is a title (or hook) plus a logo element.
- *Contrast:* every theme is checked with the relative-luminance contrast ratio, (L1 + 0.05) / (L2 + 0.05) of the sRGB colours, for the
  pairs the templates draw: text on the theme background (4.5:1), primary on the theme background (3:1), and text and primary on the
  lower third's fixed dark plate `101418` (4.5:1 each; its second line is drawn in primary). Each pair under its minimum is a warning
  and `ok: false` in `response.theme.contrast`. Colours are never changed. `motion-graphics theme-check <file> --json` prints the same
  report for a file alone.
- *Reporting:* `response.theme` (label, name, the file's sha256 and size, colours, font by id or file name, logo settings, margin, base
  style, contrast) in plan and run. Each graphics/overlay stage reports the font ffmpeg-skill says it drew with (`font_used`: family,
  file name, how it was found) when the checkout reports one (2.x and later). The theme's font and logo are part of each stage's
  identity through their sha256 / font id, as any font or asset is.

**Consumers.** New top-level `themes` block, a new element type and Capability id (`motion_graphics.logo`), and optional request fields.
No existing element type, parameter, `animations`, `execution`, `provenance` or `colors` entry changes, so the agent's `check_contract()`
passes and its fatal drift is unchanged.

**Verified.** `tests/test_themes.py` renders the same document (a lower third, a title, a logo) with two themes over a grey video and
reads back from the pixels the lower third's accent in each theme's primary (and not the other's), its name and the title in each
theme's text colour, and each theme's logo; and from ffmpeg-skill's report (or, on a checkout that does not report it, the command it
ran) that the lower third and the title were drawn with each theme's font (a registry font for one, a font file for the other). A
low-contrast theme gives one warning per failing pair. Run against ffmpeg-skill 3.2.0 (main), 2.24.1 and 0.12.5.

## ADR-30: layer export: each element drawn alone on a transparent canvas by the call that burned it, one file each, with a manifest

**Context.** Roadmap step 8 (ADR-26 recorded why it could not be built): beside the burned programme, each element rendered alone on
transparent with the same timing, one file per element and a manifest (element id, type, start, end, box), so the graphics can be rebuilt
in an NLE; done when the layers composited over the clean programme equal the burned programme within a stated PSNR. ffmpeg-skill 3.2.3
added what ADR-26 asked for: `background.py --transparent` (a canvas whose every pixel is alpha 0, checked), and `graphics.py` /
`overlay.py --keep-alpha` (drawn onto an input's alpha and written in an alpha codec, `--alpha-codec prores4444|qtrle|png|vp9`,
`--alpha-mode straight|premultiplied`, with an `alpha` verification step and `verified`).

**Decision.**
- *Request:* `options.layer_export {directory, alpha_codec? (prores4444), alpha_mode? (straight)}`; one option for the whole document,
  like `platform`. Every element gets a layer; there is no per-element switch (a caller that wants fewer layers sends fewer elements).
  Element ids that differ only in letter case are refused with the option (`layer_name_collision`): their files would be one file on a
  case-insensitive file system.
- *Files:* `<directory>/<element id>.mov` (`.webm` for vp9) and `<directory>/manifest.json`, all through PathPolicy (inside the workspace,
  safe names: an id that is a Windows device name is refused there), none the input or the programme, an existing one replaced only with
  `document.output.overwrite`; all checked before anything renders.
- *Timing:* each layer has the programme's size, frame rate and length and starts at 0 s, the element showing at its own start..end.
  Not a clip of the element's window: a `video_overlay` / `shape` shows the frames of its clip at the programme's own times (overlay
  `--video` without `--place` does not re-time the clip), so only a full-length canvas gives the same frames without re-timing anything
  here. A layer laid at 0 s on an upper track needs no offsets.
- *How:* one canvas, `ffmpeg-skill/background --transparent` at the source's width, height, frame rate (as probed, a decimal) and
  duration, in ProRes 4444 (ffmpeg-skill's default alpha line: a YUV picture with alpha, like the video each element is burned into; the
  layers are in the requested codec), then `ffmpeg-skill/color --retag` (a stream copy) gives it the programme's colour tags (`bt709` for
  an SDR programme; `bt2020-pq` / `bt2020-hlg` / `bt601` when the programme says so; none when it names none of these). It is a derived
  input in the work dir with its own identity (tags included) and manifest, reused like a shape clip.
- *Colour tags:* graphics / overlay `--keep-alpha` keep the tags of the picture they draw on, so every layer carries the canvas's. An
  untagged layer is not harmless: a compositor that negotiates colour (FFmpeg 7.1 and later, which ffmpeg-skill/overlay uses there)
  read it as "unknown" and converted the BT.709 picture under it, everywhere, on every pass (each pass lost ~32 dB of PSNR where the
  layer was transparent; CI on FFmpeg 8.0 and 9.0 measured 20 dB for the stack). Retagged, a pass changes the picture under a transparent
  layer no more than a programme stage does (54-58 dB). The range tag is left as the alpha line writes it (unset): `--retag` sets the
  matrix, primaries and transfer.
  Each element is drawn on it by `Executor._argv`, the same function that builds its burn: the same template / text / image / clip,
  position, margin, `--platform`, text fit, timing and fade; `--keep-alpha --alpha-codec C --alpha-mode M` take the place of the x264
  `--quality`/`--preset`, and `--audio-stream` is left out (the canvas has no audio). A shape's rectangle clip is the one the programme
  used. Layers are written after the programme, in render order.
- *Verification and reporting:* each layer is probed (size, length; a mismatch is `VALIDATION_ERROR`, like a stage); ffmpeg-skill's own
  result gives `alpha_codec`, `alpha_mode`, the `alpha` step (stored alpha plane, alpha at or above the canvas's in every frame) and
  `verified`, recorded per layer in `response.layer_export.layers[]` and the manifest. A layer ffmpeg-skill does not report verified is a
  warning and makes `layer_export.verified` false; it does not fail the run, whose programme is already checked. The plan
  (`plan`/`run --dry-run`) lists the files, the canvas and each layer's call and box, and writes nothing.
- *Box:* the element's box at rest from `regions.element_boxes` (the reserved-regions arithmetic, ADR-28), with its precision: exact for a
  shape and a sized image / video / layer, estimated for templates. This skill reads no pixels of its own (ADR-1), so a template's box is
  not measured from the layer. The theme `logo` element now gets the image's box there too (it fell through to the full frame before).
- *Checkout:* the flags are detected like any optional flag (ADR-18, `layerexport.LAYER_EXPORT_FLAGS`, choices of `--alpha-codec`
  from the contract or `--help`). Without all of them the option is `TOOL_ERROR` before anything renders (`ffmpeg_skill_lacks_flag`,
  `details.flags`; `color --retag` is among them), and a codec the checkout does not offer is `ffmpeg_skill_lacks_alpha_codec`; doctor reports capability
  `ffmpeg-skill-feature:layer_export` and `checks.layer_export`. 3.2.3 and later have them; 3.0.0, 2.24.1 and 0.12.5 do not.

**The stated PSNR.** Laid over the clean video with ffmpeg-skill/overlay (`--video`, top-left, margin 0, in the manifest's order), the
layers give the burned programme back at an average PSNR of at least 30 dB over the whole programme, and at least 5 dB closer than the
clean video is. Measured 34.1 dB (the clean video: 15.2 dB) on FFmpeg 6.1 for a title, a lower third, a fading text overlay, an image and a
shape on the 320x180 test video, and above 30 dB on CI's FFmpeg 8.0 (Linux, Windows) and 9.0 (macOS). The clean fixture is untagged; the
programme reads it as BT.709 (ffmpeg-skill labels an untagged source so), so the test labels it the same way (`color --retag bt709`, a
stream copy) before compositing, as a delivered clean programme is tagged. The residue is at anti-aliased edges and semi-transparent plates: the burn draws onto 4:2:0 in one pass, the layer is
drawn at 4:4:4 against a transparent black and converted to 4:2:0 when composited, and the two programmes are separate H.264 encodes.

**Not here.** One layer for the whole graphics track (the programme minus the video) is not offered: per element is what an NLE rebuild
needs, and their stack is the same picture. A `rendered_layer` still refuses a VP9 alpha WebM as its input (ADR-25); that is a separate
question from writing vp9 layers here.

**Consumers.** New top-level `layer_export` block, `response.conditional.layer_export`, `request.shape.options?.layer_export?`, the alpha
flags in `ffmpeg_skill.flags_used` (graphics, overlay), `ffmpeg-skill/color` among `dependencies[0].tools` / `delegates_to`, and
`execution.executables` naming background's second use and color.py --retag. No element type,
parameter, `animations`, `provenance` or `colors` entry changes. `response` and `execution` are fatal drift keys for the agent's pin
until it re-pins; `check_contract()` is unaffected.

**Verified.** `tests/test_layer_export.py` renders a title, a lower third, a fading text overlay, an image and a shape with layers, checks
every layer `verified` with its `alpha` step, the manifest (ids, types, times, exact boxes for the image and the shape, the programme's
sha256), that the shape's layer is transparent before its window and around the rectangle and opaque navy on it, then composites the
layers over the clean video with ffmpeg-skill/overlay and measures the PSNR against the burned programme; a second run reuses the canvas;
a qtrle / premultiplied layer is written and reported as such; an existing layer without overwrite is refused before rendering. On a
checkout without the flags the same tests assert the up-front refusal. Every layer is checked to carry the BT.709 tags. Run against
ffmpeg-skill 3.2.3 (main), 3.0.0 and 0.12.5.

## ADR-31: brand kit reader: `options.kit` maps a Velisa `kit@1` file onto `theme@1` or `brand_kit`

**Context.** Roadmap step 14, under the Velisa ownership decisions of 2026-11-12 (O5): one brand file drives every renderer. The
Velisa spec (`docs/specs/kit.md`, `velisa/kit@1`) is a superset of ffmpeg-skill `brand.json` and gives a mapping table onto this
skill's two existing inputs. `theme@1` refuses unknown fields (`bad_theme`), so a kit is converted, not passed as a theme.

**Decision.**
- *Request:* `options.kit` is the kit file's path (PathPolicy, at most 256 KiB, UTF-8 JSON, the same reader as a theme file). It is
  refused together with `options.themes` / `options.theme` / `options.brand_kit` (two brand inputs would compete). `options.style`
  may go with it and is the preset under it: an explicit parameter > the kit > the preset. `validate` touches no files: it checks
  the path structurally and applies nothing; `plan` and `run` read the file (`kit.load_kit`).
- *Mapping* (`kit.map_kit`, exactly the spec's table): `colors.primary` / `secondary` / `background` / `text` → the four roles;
  `font_file` → `font.font_file`; `logo` → `logo.path`; `logo_position` → `logo.position`; `logo_scale` → `logo.scale_width`;
  `logo_opacity` → `logo.opacity`; `safe_margin` → `spacing.margin` and `logo.margin`; `name` → `name`. `colours` (the remotion
  spelling) is read as `colors`. Relative paths stay relative to the kit file. The result is checked by `themes.parse_theme` like a
  theme file and then applied as a theme is (ADR-29), labelled `kit`.
- *Without all four roles* a theme cannot be made (the spec's rule): the kit becomes `options.brand_kit` with the roles it has, and
  the theme-only keys (`name`, `font_file`, `logo*`, `safe_margin`) are reported unmapped. `colors.accent` is not used as
  `secondary`; the spec leaves that a choice to state. A kit with none of the four roles is refused (`kit_without_colors`).
- *Only what the kit states is passed on.* ffmpeg-skill's `brand.json` defaults (logo scale 160, opacity 0.9, margin 48, ...) are not
  filled in; a key the kit leaves out stays out of the theme.
- *Unmapped keys are reported, not dropped:* every key with no `theme@1` / `brand_kit` counterpart (`font` as a family name — the theme
  takes `font_id` or `font_file` —, `colors.outline` / `accent`, `lang`, `styles`, `caption`, `loudness`, `fonts`, `logo_variants`,
  `contrast`, a `name` that is not a short identifier, logo settings without a logo, and keys kit@1 does not define) is listed in
  `response.kit.unmapped` with the reason, and each gives a warning. A value that maps but is out of range (a `logo_position` outside
  the nine names, a `logo_scale` over 8192, ...) is refused (`INVALID_INPUT`, `bad_kit`) rather than left out.
- *Reporting:* `response.kit {schema, file {sha256, size}, mapped_to, theme | brand_kit, unmapped, contrast?}` in plan and run; the
  mapped `theme@1` document is written there as the mapping gave it. With a theme, `response.theme` carries the contrast report on the
  kit's colours; with a brand kit, `response.kit.contrast` has the pairs whose two colours are known, and low pairs warn.

**Consumers.** Additive: a new top-level `kit` block, an optional request field (`request.shape.options?.kit?`, which the agent
reads as informational drift). `response.conditional` is not extended (the agent treats `response` as fatal drift); `kit.result`
documents the key, as `themes.result` does for `response.theme`. The existing `theme@1` and `brand_kit` inputs are unchanged. Checked
against video-production-agent `main`: `check_contract()` returns `[]` and its fatal drift is empty.

**Verified.** `tests/test_kit.py`: the fixture `tests/fixtures/kit_lagoon.json` (every `brand.json` key and every kit@1 addition)
maps onto the hand-written equivalent `theme@1` and reports the ten keys with no counterpart; both render the same document (a lower
third, a title, the logo) to the same decoded frames (md5 of the rgb24 frames), and the contrast report is the same, on the kit's colours.
A plain `brand.json` without `secondary` maps onto `brand_kit`, and a low-contrast one warns on its own colours. Run against
ffmpeg-skill 3.8.3 (main).

## ADR-32: the overlay boundary: logos, PiP, chroma key and moving graphics are placed here; plain still compositing in an edit is video-editing-skill's

**Context.** Three repositories composite one picture over another: this skill (`image_overlay`, `logo`, `video_overlay`,
`rendered_layer`), video-editing-skill (`OVERLAY`) and ffmpeg-skill (`overlay`, `broll`). The jobs were split by name only, and
PiP and chroma key had no stated owner although `video_overlay` does them (ADR-15). The
[Velisa ownership decisions 2026-11-12](https://github.com/kajisho5/Velisa/blob/main/docs/ecosystem/DECISION_LOG.md#d21--overlays-still-compositing-graphics-placement-and-the-engine) (O10; Velisa `docs/ecosystem/DECISION_LOG.md`
D21) settled it.

**Decision.**
- This skill owns `ロゴ・PiP・クロマキー合成` and `動くグラフィックの配置`: logos, images treated as graphics (fade, theme, safe
  zones), picture-in-picture, chroma key, and the placement of moving graphics (`image_overlay`, `logo`, `video_overlay`,
  `rendered_layer`).
- Plain still compositing at a named position as part of an edit is video-editing-skill's `OVERLAY` (`静止画オーバーレイ`).
- ffmpeg-skill is the engine under both. Its `Bロール合成` is the cut-away, not PiP.
- The wiring is unchanged. A caller choosing between video-editing-skill's `OVERLAY` (the agent's `edit.overlay`) and this skill
  (`motion.image`) reads this rule.

**Versioning.** Documentation only; no contract change.

## ADR-33: `rendered_layer` is the animated-overlay path; it reads the clip's `title.json`

**Context.** Roadmap step 12. Under the [Velisa ownership decisions 2026-11-12](https://github.com/kajisho5/Velisa/pull/156) (O1),
animated overlays are made by hyperframes-skill (one clip with alpha and IN / LOOP / OUT segments) and placed here by
`rendered_layer` (ADR-25); typed keyframes on ffmpeg-skill overlay ([ffmpeg-skill#425](https://github.com/kajisho5/ffmpeg-skill/issues/425))
are not needed for it. A caller still met two gaps: a refused `slide` did not say where to go instead, and the in / out / loop had
to be copied by hand from the `title.json` hyperframes-skill writes beside the clip (`<stem>.title.json`, hyperframes-skill
0.9.0, roadmap step 17), whose shape is the Velisa spec for title and stinger metadata (AI-video-production-OS
`docs/specs/title-and-stinger.md`, `velisa/title@1`).

**Decision.**
- *The refusal names the way.* Every `unsupported_animations` reason (`slide`, `move`, `scale`, `opacity_keyframes`) ends with
  "render the motion as a clip with alpha ... and place it with the rendered_layer element", and so does the refusal of an
  animation on a template element when its kind is one of them. SKILL.md and the `rendered_layer` description say the same.
- *`title_json`* is a new optional `rendered_layer` parameter (a path). `plan` and `run` read it (PathPolicy, at most 256 KiB,
  UTF-8 JSON); `validate` touches no files and leaves the parameters it would fill out of the element.
- *Mapping*, the spec's table: `segments.in` → `in_duration`, `segments.out` → `out_duration`, `segments.loop > 0` →
  `loop: true` (0 → `false`). A value the request states wins (a warning when it differs); a value it leaves out comes from the
  file, never the parameter's default. Nothing else in the file is used.
- *The file must describe the clip.* Its `sha256`, when present, is the clip's (else `title_json_stale`); without it, its
  `file`, when present, is the clip's name (else `title_json_other_file`); with neither, a warning. Its segments add up to the
  clip's probed length within one frame (else `title_json_segments_mismatch`). `alpha`, when present, must be `straight`:
  ffmpeg-skill/overlay composites straight alpha, so `premultiplied` is refused (`title_json_premultiplied_alpha`) rather than drawn
  with dark fringes. A `schema` other than `velisa/title@1` (a `stinger.json`, say) is `not_title_json`. All `INVALID_INPUT`, before
  anything renders.
- *Identity.* The stage identity holds the values used and the sidecar's `{sha256, size}`, not its path, so the same clip placed
  from its file and by hand renders the same pieces.
- *Reporting.* `response.title_json {<element id>: {schema, file {sha256, size}, layer_matched_by, segments, alpha?, values,
  sources}}` in plan and run.

**Consumers.** Additive. A new optional parameter on `rendered_layer` (the pinned parameters are unchanged; video-production-agent
reads a changed `parameters` block of a pinned element type as drift until it re-pins), new `unsupported_animations` reasons
(informational drift there), and a new top-level `title_json` block. `response.conditional` is not extended (the agent treats
`response` as fatal drift); `title_json.result` documents the key, as `kit.result` does for `response.kit` (ADR-31). The agent's
`motion.layer` keeps passing the numbers; passing the file instead is its choice.

**Verified.** `tests/test_title_json.py`: a refused `slide` / `move` / `scale` / `opacity_keyframes` names `rendered_layer`, on a
text overlay and on a lower third. A lower third rendered as hyperframes-skill renders title material (ProRes 4444, 24 fps, 3 s, IN 12
frames / LOOP 48 / OUT 12) with a `title.json` in the shape hyperframes-skill 0.9.0 writes (`lib/sidecar.mjs`) is placed for 6 s
from the file alone and from the numbers by hand: the pieces are the same and every decoded frame is the same (md5 of the rgb24
frames); the in is red, the two loop repeats and the cut third show the same phase, and the out is blue. The refusals each have a
case. Run against ffmpeg-skill 3.8.3 (main). The clip was made with ffmpeg, not by hyperframes-skill itself: this machine has no
headless Chromium for it.

## ADR-34 The release job tests its commit before pushing it; chore / ci / docs / test pull requests release nothing (Velisa ADR-023, D37)

2026-11-19.

The release commit is pushed with the default token, so no workflow runs on it on main. On 2026-11-19 two skills' mains broke this way (sound-design-skill, hyperframes-skill). Also, every merged pull request released a patch, `ci:` changes included.

The release job now commits and tags locally, runs `tests/test_contract.py`, `tests/test_contract_file.py`, `tests/test_release_labels.py`, `tests/test_version_source.py` and `tests/test_release_gate.py` on that commit, and only then pushes. A failure pushes nothing.

`.github/scripts/release_gate.py` lets a push release only when a pull request merged since the latest tag carries a release-level label or no label at all. The release-level labels are the ones `.github/release-drafter.yml`'s `version-resolver` maps to a bump. A pull request labelled only chore, ci, documentation, docs, test or similar releases nothing. This is imagemagick-skill's rule. release-drafter's `default` accepts only major, minor or patch, so the gate runs first, and the maintenance labels no longer map to a patch.

A version bumped by hand in a pull request is released whatever its labels. The contract is unchanged.

## ADR-35 1.0.0: the four element types with an OS-assigned capability id are STABLE; breaking changes to them ship only in a major release (Velisa ADR-031, D46)

2026-11-20.

Velisa ADR-031 ranked the 0.x Skills by stability, and this skill came second:

- 31 releases;
- `si contract-diff` gave `none` between its last measured tags, and every recent pull request was `contract:none`;
- no open roadmap step;
- open issues limited to documentation and maintenance follow-ups (#53).

`provides[].lifecycle` is `STABLE` for `title`, `lower_third`, `text_overlay` and `image_overlay`. Their capability ids (`motion_graphics.title_card`, `.lower_third`, `.text_overlay`, `.overlay`) are the ones the OS capability matrix assigns, so a registry can rely on them.

Every other element type stays `EXPERIMENTAL`:

- `bug`, `chapter`, `progress`, `countdown`, `sticker`, `hook` and `meme`: their ids are this repository's provisional choices (ADR-10 to ADR-19), and a later OS assignment may rename them;
- `shape` and `video_overlay`: issue #10 re-opens whether `shape` should delegate differently, and who owns picture-in-picture and chroma key;
- `rendered_layer` and `logo`: added on 2026-11-07.

The README's "Compatibility promise (1.0)" section is the promise: what it covers, what stays experimental, and the deprecation rule.

The contract change is a lifecycle promotion only. `si contract-diff` classifies it `none`, with rule `lifecycle-promoted` four times. `contract_version` is unchanged.

The version goes 0.4.5 -> 1.0.0 through the existing flow: the pull request carries the `major` label, which release-drafter's `version-resolver` maps to a major bump and `release_gate.py` counts as release-level. No workflow change was needed.

Tests: `tests/test_contract.py::test_provides_lifecycle_is_the_1_0_promise`.


## ADR-36 Layer export: the canvas has the programme's frame count and is asked for its rate as a rational (issue #63, waiting on kajisho5/ffmpeg-skill#840)

2026-12-03.

**Context.** On a 30000/1001 programme every layer was written at 2997/100 and could be one frame longer than the programme (issue #63). Two causes:

- the canvas length was the source's *container* length. An audio stream that outlasts the picture makes it longer: a 119-frame (3.971 s) picture under a 4.000 s AAC tone gave a 4.000 s canvas, 120 frames at 29.97;
- the canvas rate was the probe's decimal `fps` (29.97), and `ffmpeg-skill/background --fps` takes a float and writes `rate={fps:g}`. FFmpeg reads `29.97` as exactly 2997/100. Up to ffmpeg-skill 4.39.1 `--fps 30000/1001` is refused by argparse, and no other ffmpeg-skill tool that keeps alpha takes a frame rate: `graphics` / `overlay --keep-alpha` keep the rate of the picture they draw on, `color --retag` is a stream copy. This skill builds no FFmpeg command of its own (ADR-1), so the rate cannot be fixed here. kajisho5/ffmpeg-skill#840 asks for it.

**Decision.**

- *Frame count.* The canvas is asked for the programme's frame count: the video stream's `nb_frames` (else its length times its rate, else the container's length as before). For the plan this is the source; for the run it is the written programme, which every layer must match. The `--duration` given is a quarter frame short of that many frames at the rate the canvas is written at (`layerexport.canvas_seconds`). Measured with ffmpeg-skill 4.39.1 on FFmpeg 6.1.1, the canvas gets round(duration x rate) frames; a cut that keeps every frame starting before the duration would also give the same count at a quarter frame short.
- *Rate.* The rate is the stream's `r_frame_rate` as a rational. A whole rate is passed as a whole number, as before. A fractional rate is passed as the rational (`30000/1001`) when the checkout's `background` takes one, and as the decimal (`29.97`) otherwise. `FfmpegSkill.background_takes_rational_fps()` tells which by what the tool does: a `--dry-run` (nothing is written) with `--fps 30000/1001` must succeed and plan the rational into its command. It asks once per checkout, so it needs no version number (ADR-18). When ffmpeg-skill#840 ships this way, NTSC layers come out at the programme's rate with no change here. If #840 ships another interface instead (a `--fps-of FILE`, say), the detection says no, the decimal is kept, and this needs a follow-up.
- *Checks and reporting.* The canvas and each layer are probed for their frame count and `r_frame_rate`. Another frame count than the programme's is `VALIDATION_ERROR` (`details.reason` `frame_count_mismatch`), like a length mismatch. Another rate is not an error: with today's ffmpeg-skill every NTSC layer would fail. Instead:
  - `response.layer_export` and `manifest.json` gain `programme {frames, r_frame_rate, video_duration}`, each layer's `frames` and `r_frame_rate`, and `frame_alignment {frames, rate, aligned}`;
  - each layer at another rate gets a warning naming ffmpeg-skill#840.
  
  `verified` keeps its meaning (ffmpeg-skill read every layer's alpha back). The manifest's `programme.fps` and canvas `fps` stay as they were.
- *Contract.* One key is added: `layer_export.frame_timing`. `si contract-diff` classifies the change `additive` (rule `key-added`, nothing else changed). The agent's `check_contract()` gives `[]` and `contract_drift()` gives `[]` against its 1.0.0 pin, before and after.

**Measured** (1280x720 H.264, a title and a lower third, ffmpeg-skill 4.39.1, FFmpeg 6.1.1). Layers are counted by decoding (`ffprobe -count_frames`). The PSNR is of the layers laid over the clean video with `ffmpeg-skill/overlay` against the programme.

| Source | Before (1.0.0): layers | After: layers | PSNR |
|---|---|---|---|
| 30000/1001, 119 frames, 4.0 s audio | 2997/100, 120 frames | 2997/100, 119 frames | 32.97 dB before and after; the composite has 120 frames |
| 30000/1001, 120 frames | — | 2997/100, 120 frames | — |
| 24000/1001, 96 frames, 4.05 s audio | — | 2997/125, 96 frames | — |
| 30/1, 120 frames | — | 30/1, 120 frames | 42.18 dB |
| 25/1, 100 frames | — | 25/1, 100 frames | 42.30 dB |

`frame_alignment` was `{frames: true, rate: false}` for the NTSC rows and `aligned` for the whole rates.

The same 30000/1001 source with a local copy of ffmpeg-skill whose `background --fps` takes a rational (a simulation of #840, not a release) gave canvas and layers at 30000/1001 with 119 frames, a 119-frame composite at 42.15 dB, `aligned: true` and no warning. So the frame count is fixed here, and the rate waits on ffmpeg-skill#840. The 2997/100 layers also cost about 9 dB when composited by FFmpeg, and they add a frame to the composite.

**Tests.** `tests/test_layer_export.py`:

- the rational and frame-count helpers;
- what `--fps` is given with and without a rational-capable checkout;
- that the quarter-frame-short length lands inside the last frame for rates from 23.976 to 60 and up to an hour of frames;
- `frame_alignment` and the manifest fields;
- the `frame_count_mismatch` refusal;
- the dry-run detection against stand-in `background.py` scripts;
- `test_an_ntsc_programmes_layers_have_its_frames`. It renders the 119-frame 30000/1001 source under 4 s of audio and counts every layer frame by frame against the programme. It expects 30000/1001 and no warning when the checkout takes a rational, and 2997/100 with `frame_alignment.rate` false and one warning per layer when it does not.
