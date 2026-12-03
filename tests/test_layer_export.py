"""Layer export (docs/decisions.md ADR-30): beside the burned programme, every element drawn alone on a transparent canvas by the same
ffmpeg-skill call with --keep-alpha, one file per element and a manifest. Unit tests for the request option, the argv, the checkout
detection and the refusals; integration tests render a document with layers and composite them over the clean video with
ffmpeg-skill/overlay, which must give the burned programme back within the stated PSNR."""
import json
import re
import subprocess
from fractions import Fraction
from types import SimpleNamespace

import pytest

from motion_graphics import adapter
from motion_graphics.adapter import FfmpegSkill
from motion_graphics.contract import skill_contract
from motion_graphics.doctor import capability_status
from motion_graphics.errors import MotionGraphicsError
from motion_graphics.executor import CANVAS_ALPHA_CODEC, Executor
from motion_graphics.layerexport import (LAYER_EXPORT_FLAGS, LAYERS_MANIFEST_SCHEMA, alpha_step, canvas_rate, canvas_seconds, frame_alignment,
                                         frame_count, layer_file_name, manifest_document, parse_layer_export, rate_of, rate_text, retag_for)
from motion_graphics.model import parse_request
from motion_graphics.security import PathPolicy

from conftest import image_overlay_element, request_doc, shape_element, text_overlay_element, title_element
from test_integration import _executor, _skill_info

# The stated tolerance (ADR-30): the layers laid over the clean video with ffmpeg-skill/overlay give the burned programme back with an
# average PSNR of at least this over the whole programme. Both pictures are separate H.264 encodes of the same frames; the residue is the
# 4:2:0 conversion of each layer's anti-aliased edges at composite time, which the burn does in one pass.
MIN_PSNR_DB = 30.0


def lower_third_element(element_id="lt1", start=0.5, end=3.5, name="Ada Lovelace", **extra):
    return {"id": element_id, "type": "lower_third", "start": start, "end": end, "parameters": {"name": name, **extra}}


def _options(**layer_export):
    return {"layer_export": dict({"directory": "layers"}, **layer_export)}


# ---- the request option
def test_defaults_and_fields():
    doc = parse_request(request_doc([title_element()], options=_options()))
    assert doc.options["layer_export"] == {"directory": "layers", "alpha_codec": "prores4444", "alpha_mode": "straight"}
    doc = parse_request(request_doc([title_element()], options=_options(alpha_codec="qtrle", alpha_mode="premultiplied")))
    assert doc.options["layer_export"]["alpha_codec"] == "qtrle" and doc.options["layer_export"]["alpha_mode"] == "premultiplied"
    assert parse_request(request_doc([title_element()])).options["layer_export"] is None


@pytest.mark.parametrize("value, field", [
    ({"directory": "layers", "alpha_codec": "h264"}, "alpha_codec"),
    ({"directory": "layers", "alpha_mode": "linear"}, "alpha_mode"),
    ({"directory": ""}, "directory"),
    ({"alpha_codec": "qtrle"}, "directory"),
    ({"directory": 3}, "directory"),
])
def test_bad_values_are_refused(value, field):
    with pytest.raises(MotionGraphicsError) as e:
        parse_request(request_doc([title_element()], options={"layer_export": value}))
    assert e.value.code == "INVALID_REQUEST" and e.value.details["field"].endswith(field)


def test_unknown_field_and_non_object_are_refused():
    for value in ({"directory": "layers", "codec": "qtrle"}, "layers", ["layers"]):
        with pytest.raises(MotionGraphicsError) as e:
            parse_request(request_doc([title_element()], options={"layer_export": value}))
        assert e.value.code == "INVALID_REQUEST"


def test_ids_differing_only_in_case_are_refused_for_a_layer_export():
    els = [title_element("Intro"), title_element("intro", start=2.0, end=3.0)]
    parse_request(request_doc(els))  # fine without a layer export
    with pytest.raises(MotionGraphicsError) as e:
        parse_request(request_doc(els, options=_options()))
    assert e.value.details["reason"] == "layer_name_collision" and e.value.details["ids"] == ["Intro", "intro"]
    with pytest.raises(MotionGraphicsError):
        parse_layer_export({"directory": "x"}, ["A.b", "a.B"])


def test_file_names_follow_the_codec_container():
    assert layer_file_name("t1", "prores4444") == "t1.mov" and layer_file_name("t1", "qtrle") == "t1.mov"
    assert layer_file_name("t1", "png") == "t1.mov" and layer_file_name("t1", "vp9") == "t1.webm"


# ---- the argv
def _argv(element, alpha=("prores4444", "straight"), audio_stream=1, platform=None):
    doc = parse_request(request_doc([element]))
    asset = {"path": "/abs/logo.png"} if element["type"] in ("image_overlay", "shape") else None
    return Executor(PathPolicy("."), skill=None)._argv(doc.elements[0], "/abs/canvas.mov", "/abs/layers/x.mov", asset, None, 18, "medium",
                                                       audio_stream, platform, alpha=alpha)


def _without(argv, flags):
    """argv with the given flags removed, each with its number of values."""
    out, i = [], 0
    while i < len(argv):
        if argv[i] in flags:
            i += 1 + flags[argv[i]]
            continue
        out.append(argv[i])
        i += 1
    return out


@pytest.mark.parametrize("element", [title_element(), lower_third_element(), text_overlay_element(), image_overlay_element()])
def test_a_layer_is_the_same_call_with_the_alpha_flags(element):
    tool, argv, _ = _argv(element, platform="youtube")
    _, burned, _ = _argv(element, alpha=None, platform="youtube")
    assert argv[argv.index("--alpha-codec") + 1] == "prores4444" and argv[argv.index("--alpha-mode") + 1] == "straight" and "--keep-alpha" in argv
    # no x264 settings and no audio track choice (the canvas has no audio); everything else is the burn's argv
    for flag in ("--crf", "--quality", "--preset", "--audio-stream"):
        assert flag not in argv
    assert "--audio-stream" in burned and "--preset" in burned
    assert _without(argv, {"--keep-alpha": 0, "--alpha-codec": 1, "--alpha-mode": 1}) == _without(burned, {"--crf": 1, "--preset": 1, "--audio-stream": 1})
    assert argv[0] == "/abs/canvas.mov" and argv[argv.index("-o") + 1] == "/abs/layers/x.mov"


def test_alpha_mode_and_codec_are_passed_through():
    _, argv, _ = _argv(text_overlay_element(), alpha=("qtrle", "premultiplied"))
    assert argv[argv.index("--alpha-codec") + 1] == "qtrle" and argv[argv.index("--alpha-mode") + 1] == "premultiplied"


# ---- the checkout
def _tools(**extra):
    tools = {t: {"input_schema": {"properties": {f: {} for f in fl + ("quality",)}}} for t, fl in adapter.REQUIRED_FLAGS.items()}
    tools["background"] = {"input_schema": {"properties": {f: {} for f in adapter.GENERATOR_TOOLS["background"]}}}
    for tool, props in extra.items():
        tools.setdefault(tool, {"input_schema": {"properties": {}}})["input_schema"]["properties"].update(props)
    return tools


def test_check_tools_detects_the_alpha_flags():
    feature = adapter.check_tools(_tools())[1]["layer_export"]
    assert feature["supported"] is False and "background.transparent" in feature["missing"] and "graphics.keep_alpha" in feature["missing"]
    assert "color.retag" in feature["missing"]
    codecs = {"enum": ["png", "prores4444", "qtrle", "vp9"]}
    full = {tool: {f: (codecs if f == "alpha_codec" else {}) for f in flags} for tool, flags in LAYER_EXPORT_FLAGS.items()}
    feature = adapter.check_tools(_tools(**full))[1]["layer_export"]
    assert feature == {"supported": True, "missing": [], "alpha_codecs": ["png", "prores4444", "qtrle", "vp9"]}
    # a tool offering fewer codecs narrows the list; a tool missing one flag makes the feature unsupported
    full["overlay"]["alpha_codec"] = {"enum": ["prores4444", "qtrle"]}
    assert adapter.check_tools(_tools(**full))[1]["layer_export"]["alpha_codecs"] == ["prores4444", "qtrle"]
    del full["graphics"]["keep_alpha"]
    assert adapter.check_tools(_tools(**full))[1]["layer_export"] == {"supported": False, "missing": ["graphics.keep_alpha"], "alpha_codecs": None}


def test_alpha_codec_choices_are_read_from_help():
    props = adapter.flags_from_help("usage: graphics.py [--keep-alpha] [--alpha-codec {png,prores4444,qtrle,vp9}]\n")
    assert props["keep_alpha"] == {} and props["alpha_codec"] == {"enum": ["png", "prores4444", "qtrle", "vp9"]}


def _info(supported=True, codecs=("png", "prores4444", "qtrle", "vp9")):
    feature = {"supported": supported, "missing": [] if supported else ["background.transparent", "graphics.keep_alpha"],
               "alpha_codecs": list(codecs) if supported else None}
    return SimpleNamespace(directory="/x", version="3.2.2", template_support=lambda t: True, tool_support=lambda t: True, takes_place=lambda: True,
                           takes_overwrite=lambda tool: True, takes_platform=lambda tool: True, takes_flag=lambda tool, flag: True,
                           layer_export=lambda: dict(feature), supported=True)


def test_an_old_checkout_refuses_a_layer_export_before_rendering():
    ex = Executor(PathPolicy("."), skill=SimpleNamespace(info=lambda: _info(False)))
    with pytest.raises(MotionGraphicsError) as e:
        ex._check_checkout(parse_request(request_doc([title_element()], options=_options())))
    assert e.value.code == "TOOL_ERROR" and e.value.details["reason"] == "ffmpeg_skill_lacks_flag" and e.value.retryable is False
    assert e.value.details["flags"] == ["background.transparent", "graphics.keep_alpha"]
    assert "ffmpeg-skill/background --transparent" in e.value.message and "ffmpeg-skill/graphics --keep-alpha" in e.value.message
    ex._check_checkout(parse_request(request_doc([title_element()])))  # without the option nothing changes


def test_a_codec_the_checkout_does_not_offer_is_refused():
    ex = Executor(PathPolicy("."), skill=SimpleNamespace(info=lambda: _info(codecs=("prores4444", "qtrle"))))
    with pytest.raises(MotionGraphicsError) as e:
        ex._check_checkout(parse_request(request_doc([title_element()], options=_options(alpha_codec="vp9"))))
    assert e.value.details["reason"] == "ffmpeg_skill_lacks_alpha_codec" and e.value.details["alpha_codec"] == "vp9"
    ex._check_checkout(parse_request(request_doc([title_element()], options=_options(alpha_codec="qtrle"))))
    # the canvas is always drawn in CANVAS_ALPHA_CODEC, so a checkout without it is refused whatever the layers' codec
    ex = Executor(PathPolicy("."), skill=SimpleNamespace(info=lambda: _info(codecs=("qtrle",))))
    with pytest.raises(MotionGraphicsError) as e:
        ex._check_checkout(parse_request(request_doc([title_element()], options=_options(alpha_codec="qtrle"))))
    assert e.value.details["alpha_codec"] == CANVAS_ALPHA_CODEC


def test_doctor_reports_the_feature():
    assert capability_status(_info(True), {"_unavailable": True})["ffmpeg-skill-feature:layer_export"] == "supported"
    assert capability_status(_info(False), {"_unavailable": True})["ffmpeg-skill-feature:layer_export"] == "unsupported"
    assert capability_status(None, {})["ffmpeg-skill-feature:layer_export"] == "unsupported"


# ---- where the files go
def test_existing_layer_files_need_overwrite(tmp_path):
    (tmp_path / "layers").mkdir()
    (tmp_path / "layers" / "t1.mov").write_bytes(b"x")
    ex = Executor(PathPolicy(str(tmp_path)), skill=None)
    doc = parse_request(request_doc([title_element()], options=_options()))
    with pytest.raises(MotionGraphicsError) as e:
        ex._layer_paths(doc, tmp_path / "video.mp4", tmp_path / "out.mp4")
    assert e.value.code == "OUTPUT_ERROR" and e.value.details["reason"] == "exists"
    paths = ex._layer_paths(parse_request(request_doc([title_element()], overwrite=True, options=_options())), tmp_path / "video.mp4", tmp_path / "out.mp4")
    assert paths["files"]["t1"] == (tmp_path / "layers" / "t1.mov").resolve() and paths["manifest"].name == "manifest.json"


def test_a_layer_file_may_not_be_the_programme_or_leave_the_workspace(tmp_path):
    ex = Executor(PathPolicy(str(tmp_path)), skill=None)
    doc = parse_request(request_doc([title_element()], output="layers/t1.mov", options=_options()))
    with pytest.raises(MotionGraphicsError) as e:
        ex._layer_paths(doc, tmp_path / "video.mp4", (tmp_path / "layers" / "t1.mov").resolve())
    assert e.value.details["reason"] == "layer_is_output"
    with pytest.raises(MotionGraphicsError) as e:
        ex._layer_paths(parse_request(request_doc([title_element()], options={"layer_export": {"directory": "../elsewhere"}})),
                        tmp_path / "video.mp4", tmp_path / "out.mp4")
    assert e.value.code == "PATH_NOT_ALLOWED"


def test_a_failed_layer_leaves_no_earlier_manifest_behind(tmp_path):
    """With overwrite, the manifest of an earlier run goes before the first layer is drawn: a failure part-way leaves no manifest that
    describes layer files which were removed or rewritten since."""
    (tmp_path / "layers").mkdir()
    (tmp_path / "layers" / "manifest.json").write_text("{}", encoding="utf-8")
    (tmp_path / "layers" / "t1.mov").write_bytes(b"old")

    def fail(*a, **k):
        raise MotionGraphicsError("TOOL_ERROR", "drawing failed", {"reason": "tool_failed"})
    skill = SimpleNamespace(info=lambda: _info(), run_tool=fail)
    ex = Executor(PathPolicy(str(tmp_path)), skill=skill)
    ex._canvas = lambda work_dir, params: {"path": str(tmp_path / "canvas.mov"), "record": {"parameters": params}}
    doc = parse_request(request_doc([title_element()], overwrite=True, options=_options()))
    paths = ex._layer_paths(doc, tmp_path / "video.mp4", tmp_path / "out.mp4")
    with pytest.raises(MotionGraphicsError):
        ex._export_layers(doc, doc.ordered_elements(), paths, {}, {}, {}, 320, 180, 6.0, 25.0, tmp_path, ".mp4", 18, "medium", None,
                          tmp_path / "out.mp4", {"sha256": "x", "duration": 6.0})
    assert not (tmp_path / "layers" / "manifest.json").exists() and not (tmp_path / "layers" / "t1.mov").exists()


# ---- the manifest and the contract
def test_manifest_document_shape():
    layer = {"id": "t1", "type": "title", "start": 0.0, "end": 2.0, "box": {"x": 1, "y": 2, "width": 3, "height": 4}, "box_precision": "estimated",
             "file": "t1.mov", "path": "/abs/layers/t1.mov", "sha256": "ab", "size": 10, "duration": 6.0, "alpha_codec": "prores4444",
             "alpha_mode": "straight", "verified": True, "alpha": {"step": "alpha", "ok": True}, "seconds": 1.0, "tool_commands_observed": ["x"]}
    m = manifest_document({"file": "out.mp4"}, {"alpha_codec": "prores4444", "alpha_mode": "straight"}, {"width": 320}, [layer])
    assert m["schema"] == LAYERS_MANIFEST_SCHEMA and m["verified"] is True
    assert "path" not in m["layers"][0] and "tool_commands_observed" not in m["layers"][0] and m["layers"][0]["file"] == "t1.mov"
    assert manifest_document({}, {"alpha_codec": "qtrle", "alpha_mode": "straight"}, {}, [dict(layer, verified=None)])["verified"] is False


@pytest.mark.parametrize("video, tags", [
    ({"color_space": "bt709", "color_transfer": "bt709"}, "bt709"),
    ({"color_space": "bt2020nc", "color_transfer": "smpte2084"}, "bt2020-pq"),
    ({"color_space": "bt2020nc", "color_transfer": "arib-std-b67"}, "bt2020-hlg"),
    ({"color_space": "smpte170m"}, "bt601"), ({"color_space": "bt470bg"}, "bt601"),
    ({"color_space": "bt2020nc", "color_transfer": "bt2020-10"}, None), ({}, None),
])
def test_the_canvas_takes_the_programmes_colour_tags(video, tags):
    assert retag_for(video) == tags


def test_alpha_step_is_read_from_the_tool_result():
    assert alpha_step({"verification": [{"step": "probe", "ok": True}, {"step": "alpha", "ok": False, "reason": "no_alpha_plane"}]})["reason"] == "no_alpha_plane"
    assert alpha_step({"verification": [{"step": "probe", "ok": True}]}) is None and alpha_step(None) is None


def test_contract_declares_the_layer_export():
    c = skill_contract()
    assert c["response"]["conditional"]["layer_export"] == {"in": ["run", "plan"], "when": "options.layer_export is given", "shape": "see layer_export.result"}
    assert c["layer_export"]["request_field"] == "options.layer_export"
    assert c["layer_export"]["requires"]["ffmpeg_skill_flags"]["background"] == ["transparent", "fps", "alpha_codec", "alpha_mode"]
    assert "layer_export?" in c["request"]["shape"]["options?"]
    for tool in ("graphics", "overlay"):
        assert {"keep_alpha", "alpha_codec", "alpha_mode"} <= set(c["ffmpeg_skill"]["flags_used"][tool])
    # an option, not an element type: no element type, parameter type or provides entry changes
    assert all(t["type"] != "layer_export" for t in c["element_types"])


# ---- real renders
def _supported(skill_dir):
    return _skill_info(skill_dir).layer_export()["supported"]


def _psnr(a, b):
    out = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(a), "-i", str(b), "-lavfi", "psnr", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    m = re.search(r"PSNR y:([\d.inf]+) u:([\d.inf]+) v:([\d.inf]+) average:([\d.inf]+) min:([\d.inf]+)", out)
    assert m, out[-2000:]
    return float(m.group(4))


def _psnr_by_half_second(a, b):
    """The mean per-frame PSNR of each half second (25 fps: 12-13 frames), reported with a failing PSNR."""
    out = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(a), "-i", str(b), "-lavfi", "psnr=stats_file=-",
                          "-f", "null", "-"], capture_output=True, text=True).stdout
    frames = [float(m.group(1)) if m.group(1) != "inf" else 99.0 for m in re.finditer(r"psnr_avg:([\d.]+|inf)", out)]
    return [round(sum(frames[i:i + 12]) / len(frames[i:i + 12]), 1) for i in range(0, len(frames), 12)]


def _stream(path):
    """pix_fmt, range, matrix, primaries and transfer of a file's video stream (reported with a failing PSNR)."""
    return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=pix_fmt,color_range,color_space,color_primaries,color_transfer,start_pts,start_time,r_frame_rate,nb_frames", "-of", "csv=p=0", str(path)],
                          capture_output=True, text=True).stdout.strip()


def _rgba(path, t, crop):
    """Mean R, G, B, A of a cropped region of the frame at time t."""
    out = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1",
                          "-vf", f"format=rgba,crop={crop},scale=1:1:flags=area", "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
                         capture_output=True, check=True).stdout
    assert len(out) == 4
    return tuple(out)


def _composite(skill_dir, workspace, manifest):
    """The layers over the clean video, in the manifest's order, each with ffmpeg-skill/overlay at 0,0 (how an NLE stacks them).
    Returns every step's file: step i is the clean video with layers 0..i on it."""
    skill = FfmpegSkill(skill_dir)
    # the clean video is the untagged fixture; the programme read it as BT.709 (ffmpeg-skill labels an untagged source so, tags only), and
    # the layers say BT.709: the clean video is labelled the same way first (a stream copy), as a delivered clean programme would be
    base, steps = workspace / "clean.mp4", []
    skill.run_tool("color", [str(workspace / "video.mp4"), "--retag", "bt709", "-o", str(base), "--overwrite"])
    for i, layer in enumerate(manifest["layers"]):
        out = workspace / f"comp{i}.mp4"
        skill.run_tool("overlay", [str(base), "--video", str(workspace / "layers" / layer["file"]), "--position", "top-left", "--margin", "0",
                                   "-o", str(out), "--overwrite"])
        steps.append(out)
        base = out
    return steps


def test_layers_composited_over_the_clean_video_give_the_programme_back(skill_dir, workspace):
    """Roadmap step 8's check: each element alone on transparent, the same timing, one file each and a manifest; the layers laid over the
    clean programme equal the burned programme within MIN_PSNR_DB."""
    elements = [title_element("t1", start=0.0, end=2.0, title="Layers"), lower_third_element("lt1", start=0.5, end=3.5),
                text_overlay_element("txt1", start=1.0, end=4.0, text="Hello", position="bottom-right"),
                image_overlay_element("img1", start=2.0, end=5.0, position="top-left", margin=8),
                shape_element("box1", start=3.0, end=5.5, position="top-right", margin=10)]
    elements[2]["animation"] = {"kind": "fade", "parameters": {"duration": 0.4}}
    doc = request_doc(elements, options=_options())
    if not _supported(skill_dir):
        with pytest.raises(MotionGraphicsError) as e:
            _executor(skill_dir, workspace).response(doc)
        assert e.value.code == "TOOL_ERROR" and e.value.details["reason"] == "ffmpeg_skill_lacks_flag"
        assert not (workspace / "out" / "out.mp4").exists() and not (workspace / "layers").exists()  # refused before anything rendered
        return
    plan = Executor(PathPolicy(str(workspace)), _executor(skill_dir, workspace).skill, dry_run=True).response(doc)
    assert [lay["file"] for lay in plan["layer_export"]["layers"]] == ["t1.mov", "lt1.mov", "txt1.mov", "img1.mov", "box1.mov"]
    assert not (workspace / "layers").exists()  # a plan writes nothing

    res = _executor(skill_dir, workspace).response(doc)
    le = res["layer_export"]
    assert le["verified"] is True and le["alpha_codec"] == "prores4444" and le["alpha_mode"] == "straight"
    assert le["canvas"]["tool"] == "ffmpeg-skill/background" and le["canvas"]["parameters"]["alpha_codec"] == CANVAS_ALPHA_CODEC
    manifest = json.loads((workspace / "layers" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == LAYERS_MANIFEST_SCHEMA and manifest["verified"] is True
    assert manifest["programme"]["sha256"] == res["output"]["sha256"]
    assert [(lay["id"], lay["type"], lay["start"], lay["end"]) for lay in manifest["layers"]] == [(e["id"], e["type"], e["start"], e["end"]) for e in
                                                                                                 sorted(elements, key=lambda e: (e["start"], e["id"]))]
    # the canvas got the programme's colour tags, and every layer drawn on it carries them (an untagged layer is read as BT.601 by a
    # compositor that negotiates colour, and the picture under it is converted)
    assert le["canvas"]["parameters"]["color_tags"] == "bt709" and le["canvas"]["retag"]["verified"] is True
    for lay in le["layers"]:
        assert _stream(workspace / "layers" / lay["file"]).split(",")[2:5] == ["bt709", "bt709", "bt709"], lay["file"]
    for lay in le["layers"]:
        assert lay["verified"] is True and lay["alpha"]["ok"] is True and lay["alpha"]["written"]["alpha_plane"] is True, lay
        assert lay["alpha_codec"] == "prores4444" and abs(lay["duration"] - 6.0) <= 0.25
        assert (workspace / "layers" / lay["file"]).is_file()
    boxes = {lay["id"]: lay for lay in manifest["layers"]}
    assert boxes["box1"]["box"] == {"x": 320 - 10 - 160, "y": 10, "width": 160, "height": 60} and boxes["box1"]["box_precision"] == "exact"
    assert boxes["img1"]["box"] == {"x": 8, "y": 8, "width": 64, "height": 64} and boxes["img1"]["box_precision"] == "exact"

    # a layer is transparent outside its element's window and where nothing is drawn, and carries the graphic inside it
    box_layer = workspace / "layers" / "box1.mov"
    assert _rgba(box_layer, 1.0, "40:20:200:20")[3] == 0               # before the shape's window
    r, g, b, a = _rgba(box_layer, 4.0, "40:20:200:20")
    assert a >= 250 and b > r + 60, (r, g, b, a)                       # navy, opaque, inside it
    assert _rgba(box_layer, 4.0, "40:20:20:120")[3] == 0               # away from the shape

    steps = _composite(skill_dir, workspace, manifest)
    burned = workspace / "out" / "out.mp4"
    with_layers, without = _psnr(steps[-1], burned), _psnr(workspace / "clean.mp4", burned)
    # each composite step against the programme stage that burned the same elements, so a failure names the layer that differs
    work = workspace / ".motion-graphics" / res["provenance"]["document_id"]
    stages = [work / f"{op['operation_id'][:16]}.mp4" for op in res["operations"][:-1]] + [burned]
    per_layer = {lay["id"]: _psnr(step, stage) for lay, step, stage in zip(manifest["layers"], steps, stages)}
    if not (with_layers >= MIN_PSNR_DB and with_layers > without + 5):
        pytest.fail(json.dumps({"with_layers": with_layers, "without": without, "per_layer": per_layer,
                                "streams": {lay["id"]: _stream(workspace / "layers" / lay["file"]) for lay in manifest["layers"]},
                                "clean": _stream(workspace / "clean.mp4"), "burned": _stream(burned),
                                "by_half_second": {lay["id"]: _psnr_by_half_second(step, stage) for lay, step, stage in zip(manifest["layers"], steps, stages)},
                                # what each pass changed where its own layer is transparent: composite step i-1 -> i, programme stage i-1 -> i
                                "composite_pass": [_psnr_by_half_second(a, b)[:1] for a, b in zip(steps, steps[1:])],
                                "programme_pass": [_psnr_by_half_second(a, b)[:1] for a, b in zip(stages, stages[1:])],
                                "step_streams": [_stream(x) for x in steps], "stage_streams": [_stream(x) for x in stages]}))

    # again with overwrite: the canvas is reused, the layers are written again
    res2 = _executor(skill_dir, workspace).response(request_doc(elements, overwrite=True, options=_options()))
    assert res2["layer_export"]["canvas"]["status"] == "reused" and res2["layer_export"]["verified"] is True


def test_a_lossless_layer_in_another_codec(skill_dir, workspace):
    doc = request_doc([text_overlay_element("cap", start=1.0, end=3.0, text="Lossless")], output="out/one.mp4",
                      options=_options(alpha_codec="qtrle", alpha_mode="premultiplied"))
    if not _supported(skill_dir):
        with pytest.raises(MotionGraphicsError) as e:
            _executor(skill_dir, workspace).response(doc)
        assert e.value.details["reason"] == "ffmpeg_skill_lacks_flag"
        return
    res = _executor(skill_dir, workspace).response(doc)
    lay = res["layer_export"]["layers"][0]
    assert lay["file"] == "cap.mov" and lay["alpha_codec"] == "qtrle" and lay["alpha_mode"] == "premultiplied" and lay["verified"] is True
    assert lay["alpha"]["written"]["codec"] == "qtrle"
    # an existing layer without overwrite is refused before anything renders
    (workspace / "out" / "one.mp4").unlink()
    with pytest.raises(MotionGraphicsError) as e:
        _executor(skill_dir, workspace).response(doc)
    assert e.value.details["reason"] == "exists" and not (workspace / "out" / "one.mp4").exists()


# ---- the programme's frame rate and frame count (ADR-36, issue #63)
NTSC_FRAMES = 119  # 3.97 s at 30000/1001, under a 4.0 s audio stream: the container is longer than the picture


def test_the_rate_is_read_as_a_rational():
    assert rate_of({"r_frame_rate": "30000/1001", "fps": 29.97}) == Fraction(30000, 1001)
    assert rate_of({"r_frame_rate": "25/1"}) == 25
    # a probe without r_frame_rate falls back to the decimal; 0/0 and garbage are no rate
    assert rate_of({"fps": 29.97}) == Fraction(2997, 100) and rate_of({"r_frame_rate": "0/0", "fps": 0}) is None
    assert rate_of({"r_frame_rate": "x/y"}) is None and rate_of({}) is None
    assert rate_text(Fraction(30000, 1001)) == "30000/1001" and rate_text(Fraction(30)) == "30/1" and rate_text(None) is None


def test_the_frame_count_is_the_video_streams():
    assert frame_count({"nb_frames": 119, "duration": 3.970633}, Fraction(30000, 1001), 4.0) == 119
    assert frame_count({"nb_frames": "119"}, None) == 119
    # without a container count: the stream's length times its rate, else the container's length
    assert frame_count({"duration": 3.970633}, Fraction(30000, 1001), 4.0) == 119
    assert frame_count({}, Fraction(25), 6.0) == 150 and frame_count({}, None, 6.0) is None and frame_count({}, Fraction(25)) is None


@pytest.mark.parametrize("rate, rational, arg, written", [
    (Fraction(30000, 1001), True, "30000/1001", Fraction(30000, 1001)),
    (Fraction(30000, 1001), False, "29.97", Fraction(2997, 100)),      # what ffmpeg-skill#840 is about
    (Fraction(24000, 1001), False, "23.976", Fraction(2997, 125)),
    (Fraction(60000, 1001), True, "60000/1001", Fraction(60000, 1001)),
    (Fraction(30), True, "30", Fraction(30)), (Fraction(25), False, "25", Fraction(25)),
])
def test_what_background_fps_is_given(rate, rational, arg, written):
    assert canvas_rate(rate, rational) == (arg, written)


@pytest.mark.parametrize("frames, rate", [(119, Fraction(2997, 100)), (120, Fraction(30000, 1001)), (96, Fraction(2997, 125)), (150, Fraction(25)),
                                          (1, Fraction(30)), (107892, Fraction(30000, 1001)), (240, Fraction(60000, 1001))])
def test_the_canvas_length_lands_inside_its_last_frame(frames, rate):
    # written to the millisecond, it is still within ((frames - 0.5) / rate, frames / rate]: the frame count either cut rule gives
    seconds = float(f"{canvas_seconds(frames, rate):.3f}")
    assert (frames - Fraction(1, 2)) / rate < Fraction(str(seconds)) <= Fraction(frames) / rate


def test_frame_alignment_compares_each_layer_with_the_programme():
    prog = {"frames": 119, "r_frame_rate": "30000/1001"}
    same = {"frames": 119, "r_frame_rate": "30000/1001"}
    assert frame_alignment(prog, [same, same]) == {"frames": True, "rate": True, "aligned": True}
    assert frame_alignment(prog, [same, dict(same, r_frame_rate="2997/100")]) == {"frames": True, "rate": False, "aligned": False}
    assert frame_alignment(prog, [dict(same, frames=120)]) == {"frames": False, "rate": True, "aligned": False}
    assert frame_alignment({}, [same]) == {"frames": None, "rate": None, "aligned": False}
    m = manifest_document(dict(prog, file="out.mp4"), {"alpha_codec": "prores4444", "alpha_mode": "straight"}, {}, [dict(same, id="t1", verified=True)])
    assert m["layers"][0]["frames"] == 119 and m["layers"][0]["r_frame_rate"] == "30000/1001" and m["frame_alignment"]["aligned"] is True


def _rate_skill(rational):
    return SimpleNamespace(info=lambda: _info(), background_takes_rational_fps=lambda: rational)


@pytest.mark.parametrize("rational, fps, r_frame_rate, duration", [(True, "30000/1001", "30000/1001", "3.962"), (False, "29.97", "2997/100", "3.962")])
def test_the_canvas_is_asked_for_the_programmes_frames(rational, fps, r_frame_rate, duration):
    video = {"r_frame_rate": "30000/1001", "fps": 29.97, "nb_frames": NTSC_FRAMES, "duration": 3.970633}
    p = Executor(PathPolicy("."), skill=_rate_skill(rational))._canvas_parameters(1280, 720, 4.0, 29.97, "bt709", video)
    assert (p["fps"], p["r_frame_rate"], p["frames"], p["duration"]) == (fps, r_frame_rate, NTSC_FRAMES, duration)
    # a whole rate never needs the rational, and a checkout that is not asked (no detection on the handle) gets the decimal
    p = Executor(PathPolicy("."), skill=SimpleNamespace(info=lambda: _info()))._canvas_parameters(320, 180, 6.0, 25.0, None,
                                                                                                 {"r_frame_rate": "25/1", "nb_frames": 150})
    assert (p["fps"], p["r_frame_rate"], p["frames"], p["duration"]) == ("25", "25/1", 150, "5.990")
    # nothing probed: the earlier parameters, the source's length at its decimal rate
    assert Executor(PathPolicy("."), skill=None)._canvas_parameters(320, 180, 6.0, 25.0, None) == {
        "width": 320, "height": 180, "duration": "6.000", "fps": "25", "frames": None, "r_frame_rate": "25/1", "alpha_codec": CANVAS_ALPHA_CODEC,
        "color_tags": None}


def test_a_layer_with_another_frame_count_is_refused(tmp_path):
    layer = tmp_path / "t1.mov"
    layer.write_bytes(b"x")
    probe = {"duration": 4.004, "video": {"width": 1280, "height": 720, "r_frame_rate": "2997/100", "nb_frames": 120, "duration": 4.004}}
    ex = Executor(PathPolicy(str(tmp_path)), skill=SimpleNamespace(info=lambda: _info(), probe=lambda path, timeout=None: probe))
    with pytest.raises(MotionGraphicsError) as e:
        ex._validate_layer_file(layer, "layer", 1280, 720, 4.0, NTSC_FRAMES)
    assert e.value.code == "VALIDATION_ERROR" and e.value.details["reason"] == "frame_count_mismatch"
    assert e.value.details["frames"] == 120 and e.value.details["expected"] == NTSC_FRAMES and e.value.details["r_frame_rate"] == "2997/100"
    meta = ex._validate_layer_file(layer, "layer", 1280, 720, 4.0, 120)
    assert meta["frames"] == 120 and meta["r_frame_rate"] == "2997/100"


@pytest.mark.parametrize("script, expected", [
    # a checkout whose --fps plans the rational into its command
    ("import json; print(json.dumps({'status': 'completed', 'commands': ['ffmpeg -f lavfi -i color=c=black@0:size=2x2:rate=30000/1001']}))", True),
    # one whose --fps is a float (argparse refuses 30000/1001, exit 2), and one that takes it but plans the decimal
    ("import sys; sys.stderr.write('invalid float value'); sys.exit(2)", False),
    ("import json; print(json.dumps({'status': 'completed', 'commands': ['ffmpeg -f lavfi -i color=c=black@0:size=2x2:rate=29.97']}))", False),
])
def test_rational_fps_is_told_from_what_background_does(tmp_path, script, expected):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "background.py").write_text(script + "\n", encoding="utf-8")
    skill = FfmpegSkill(tmp_path)
    assert skill.background_takes_rational_fps() is expected
    (tmp_path / "scripts" / "background.py").unlink()
    assert skill.background_takes_rational_fps() is expected  # asked once per checkout
    assert FfmpegSkill(tmp_path).background_takes_rational_fps() is False  # no background tool


def test_contract_states_the_frame_timing():
    text = skill_contract()["layer_export"]["frame_timing"]
    assert "r_frame_rate" in text and "frame_count_mismatch" in text and "ffmpeg-skill#840" in text


def _ntsc_video(path):
    """A 1280x720 H.264 picture of NTSC_FRAMES frames at 30000/1001 (3.97 s) under a 4.0 s AAC tone (the case in issue #63)."""
    tmp = path.with_name("ntsc-video-only.mp4")
    ff = ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
    subprocess.run(ff + ["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30000/1001", "-frames:v", str(NTSC_FRAMES), "-c:v", "libx264", "-preset", "veryfast",
                         "-pix_fmt", "yuv420p", str(tmp)], check=True)
    audio = path.with_name("ntsc-audio.m4a")
    subprocess.run(ff + ["-f", "lavfi", "-i", "sine=f=440:sample_rate=48000", "-t", "4", "-c:a", "aac", str(audio)], check=True)
    subprocess.run(ff + ["-i", str(tmp), "-i", str(audio), "-map", "0:v", "-map", "1:a", "-c", "copy", str(path)], check=True)


def _counted(path):
    """(r_frame_rate, frames counted by decoding) of a file's video stream."""
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate,nb_read_frames",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    s = json.loads(out)["streams"][0]
    return s["r_frame_rate"], int(s["nb_read_frames"])


def test_an_ntsc_programmes_layers_have_its_frames(skill_dir, workspace):
    """Issue #63: on a 30000/1001 programme whose audio is longer than its picture, every layer has the programme's frame count (it had
    one more), and its rate when the checkout's background --fps takes a rational (kajisho5/ffmpeg-skill#840); until then 2997/100,
    reported in frame_alignment and as a warning."""
    _ntsc_video(workspace / "ntsc.mp4")
    elements = [title_element("el1_title", start=0.0, end=2.0, title="Layers"), lower_third_element("el2_lower_third", start=1.0, end=3.5)]
    doc = request_doc(elements, video="ntsc.mp4", output="out/ntsc.mp4", options=_options())
    if not _supported(skill_dir):
        with pytest.raises(MotionGraphicsError) as e:
            _executor(skill_dir, workspace).response(doc)
        assert e.value.details["reason"] == "ffmpeg_skill_lacks_flag"
        return
    rational = FfmpegSkill(skill_dir).background_takes_rational_fps()
    want_rate = "30000/1001" if rational else "2997/100"
    plan = Executor(PathPolicy(str(workspace)), _executor(skill_dir, workspace).skill, dry_run=True).response(doc)
    canvas = plan["layer_export"]["canvas"]["parameters"]
    assert canvas["frames"] == NTSC_FRAMES and canvas["r_frame_rate"] == want_rate and canvas["fps"] == ("30000/1001" if rational else "29.97")

    res = _executor(skill_dir, workspace).response(doc)
    le = res["layer_export"]
    assert _counted(workspace / "out" / "ntsc.mp4") == ("30000/1001", NTSC_FRAMES)
    assert le["programme"]["frames"] == NTSC_FRAMES and le["programme"]["r_frame_rate"] == "30000/1001"
    assert abs(le["programme"]["video_duration"] - NTSC_FRAMES * 1001 / 30000) < 0.002   # the picture's length, under the 4 s container
    assert le["canvas"]["frames"] == NTSC_FRAMES and le["canvas"]["r_frame_rate"] == want_rate
    for lay in le["layers"]:
        assert _counted(workspace / "layers" / lay["file"]) == (want_rate, NTSC_FRAMES), lay["file"]
        assert lay["frames"] == NTSC_FRAMES and lay["r_frame_rate"] == want_rate
    manifest = json.loads((workspace / "layers" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["programme"]["frames"] == NTSC_FRAMES and manifest["programme"]["r_frame_rate"] == "30000/1001"
    assert [lay["frames"] for lay in manifest["layers"]] == [NTSC_FRAMES, NTSC_FRAMES]
    assert manifest["frame_alignment"] == le["frame_alignment"] == {"frames": True, "rate": rational, "aligned": rational}
    rate_warnings = [w for w in res["warnings"] if "ffmpeg-skill#840" in w]
    assert len(rate_warnings) == (0 if rational else 2), res["warnings"]
