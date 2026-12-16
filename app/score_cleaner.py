"""Post-OMR MusicXML sanitizer for real-world sheet music artifacts.

Solves two common OMR failure modes on published/annotated scores (especially classical guitar
and fingered piano editions):
1. Spurious mid-piece clef-octave flips (e.g. measure numbers printed beneath treble clefs
   misread as 8vb octave clefs, dropping whole systems down an octave).
2. Fingering numbers (0-4) printed directly to the left of noteheads misread as flat (b) or
   natural (♮) accidentals (e.g. causing random Bb/Eb/Gb flats and F-naturals in G major).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


AccidentalMode = Literal["smart", "strict_key", "raw"]

SHARP_ORDER = "FCGDAEB"
FLAT_ORDER = "BEADGCF"

ALTER_TO_ACCIDENTAL = {
    -2: "flat-flat",
    -1: "flat",
    0: "natural",
    1: "sharp",
    2: "double-sharp",
}

KEY_FIFTHS_LABELS: dict[int, str] = {
    -7: "Cb major / Ab minor (7♭)",
    -6: "Gb major / Eb minor (6♭)",
    -5: "Db major / Bb minor (5♭)",
    -4: "Ab major / F minor (4♭)",
    -3: "Eb major / C minor (3♭)",
    -2: "Bb major / G minor (2♭)",
    -1: "F major / D minor (1♭)",
    0: "C major / A minor (0)",
    1: "G major / E minor (1♯)",
    2: "D major / B minor (2♯)",
    3: "A major / F# minor (3♯)",
    4: "E major / C# minor (4♯)",
    5: "B major / G# minor (5♯)",
    6: "F# major / D# minor (6♯)",
    7: "C# major / A# minor (7♯)",
}


@dataclass
class CleanReport:
    accidental_mode: AccidentalMode
    detected_fifths: int
    applied_fifths: int
    clef_octave_flips_fixed: int
    accidentals_cleaned: int
    measures_repaired: int
    fingering_noise_detected: bool


def key_alters_for_fifths(fifths: int) -> dict[str, int]:
    fifths = max(-7, min(7, int(fifths)))
    if fifths > 0:
        return {step: 1 for step in SHARP_ORDER[:fifths]}
    if fifths < 0:
        return {step: -1 for step in FLAT_ORDER[:-fifths]}
    return {}


def _get_note_staff(note_el: ET.Element) -> str:
    return note_el.findtext("staff") or "1"


def _set_pitch_alter(pitch_el: ET.Element, alter: int) -> None:
    alter_el = pitch_el.find("alter")
    if alter == 0:
        if alter_el is not None:
            pitch_el.remove(alter_el)
    else:
        if alter_el is None:
            # Insert <alter> right after <step> (standard MusicXML element order)
            alter_el = ET.Element("alter")
            children = list(pitch_el)
            insert_idx = 1 if children and children[0].tag == "step" else 0
            pitch_el.insert(insert_idx, alter_el)
        alter_el.text = str(alter)


def _fix_spurious_clef_octave_flips(root: ET.Element) -> int:
    """Fix mid-piece clef-octave-change flips caused by measure numbers printed under clefs.

    Only normalizes when a staff keeps the EXACT same clef sign & line (e.g. G2) while
    <clef-octave-change> changes mid-piece relative to the opening clef of that staff.
    Genuine clef changes (e.g. Treble <-> Bass) are never altered.
    """
    flips_fixed = 0

    for part in root.findall("part"):
        opening_clef: dict[str, tuple[str, str, int]] = {}
        active_delta: dict[str, int] = {}

        for measure in part.findall("measure"):
            # Process <attributes>/<clef> in document order
            for attrs in measure.findall("attributes"):
                for clef in list(attrs.findall("clef")):
                    staff = clef.attrib.get("number", "1")
                    sign = (clef.findtext("sign") or "").strip()
                    line = (clef.findtext("line") or "").strip()
                    oct_el = clef.find("clef-octave-change")
                    oct_chg = int(oct_el.text.strip()) if (oct_el is not None and oct_el.text) else 0

                    if staff not in opening_clef:
                        opening_clef[staff] = (sign, line, oct_chg)
                        active_delta[staff] = 0
                    else:
                        open_sign, open_line, open_oct = opening_clef[staff]
                        if sign == open_sign and line == open_line:
                            if oct_chg != open_oct:
                                # Spurious octave-clef hallucination: restore opening clef octave
                                flips_fixed += 1
                                active_delta[staff] = open_oct - oct_chg
                                if open_oct == 0 and oct_el is not None:
                                    clef.remove(oct_el)
                                elif open_oct != 0:
                                    if oct_el is None:
                                        oct_el = ET.SubElement(clef, "clef-octave-change")
                                    oct_el.text = str(open_oct)
                            else:
                                active_delta[staff] = 0
                        else:
                            # Genuine clef change (e.g., G2 -> F4); stop applying octave offset
                            active_delta[staff] = 0

            # Shift note octaves in this measure if currently compensating for a spurious clef flip
            for note in measure.findall("note"):
                pitch_el = note.find("pitch")
                if pitch_el is None:
                    continue
                staff = _get_note_staff(note)
                delta = active_delta.get(staff, 0)
                if delta != 0:
                    oct_el = pitch_el.find("octave")
                    if oct_el is not None and oct_el.text:
                        cur_oct = int(oct_el.text.strip())
                        oct_el.text = str(max(0, min(8, cur_oct + delta)))

    return flips_fixed


def _recompute_printed_accidentals(root: ET.Element) -> None:
    """Recompute all <accidental> tags cleanly from sounding <pitch><alter> & active <key>."""
    for part in root.findall("part"):
        key_alters: dict[str, int] = {}
        for measure in part.findall("measure"):
            for k in measure.findall(".//key/fifths"):
                if k.text is not None:
                    key_alters = key_alters_for_fifths(int(k.text.strip()))

            # Track active pitch alteration per (staff, step, octave) within the measure
            active: dict[tuple[str, str, str], int] = {}

            for note in measure.findall("note"):
                existing_acc = note.find("accidental")
                pitch_el = note.find("pitch")
                if pitch_el is None:
                    continue

                step = (pitch_el.findtext("step") or "").strip()
                oct_s = (pitch_el.findtext("octave") or "4").strip()
                alter_txt = pitch_el.findtext("alter")
                alter = int(alter_txt.strip()) if alter_txt else 0
                staff = _get_note_staff(note)
                pkey = (staff, step, oct_s)

                # Skip re-printing accidental on tied continuation notes
                is_tie_stop = any(
                    t.attrib.get("type") == "stop" for t in note.findall("tie")
                )
                expected = active.get(pkey, key_alters.get(step, 0))

                if alter != expected and not is_tie_stop:
                    acc_name = ALTER_TO_ACCIDENTAL.get(alter)
                    if acc_name:
                        if existing_acc is None:
                            existing_acc = ET.SubElement(note, "accidental")
                        existing_acc.text = acc_name
                else:
                    if existing_acc is not None:
                        note.remove(existing_acc)

                active[pkey] = alter


def _detect_primary_fifths(root: ET.Element) -> int:
    for k in root.findall(".//key/fifths"):
        if k.text is not None:
            try:
                return int(k.text.strip())
            except ValueError:
                pass
    return 0


def _apply_key_override(root: ET.Element, target_fifths: int) -> None:
    """Update <key><fifths> in the MusicXML (creating one in measure 1 if missing)."""
    target_fifths = max(-7, min(7, int(target_fifths)))
    for part in root.findall("part"):
        keys = part.findall(".//key/fifths")
        if keys:
            for k in keys:
                k.text = str(target_fifths)
        else:
            first_m = part.find("measure")
            if first_m is not None:
                attrs = first_m.find("attributes")
                if attrs is None:
                    attrs = ET.Element("attributes")
                    first_m.insert(0, attrs)
                key_el = ET.SubElement(attrs, "key")
                fifths_el = ET.SubElement(key_el, "fifths")
                fifths_el.text = str(target_fifths)


def _duration_to_type_and_dots(dur: int, divisions: int) -> tuple[str, int] | None:
    """Map an exact division duration to a standard MusicXML (type, dots) pair if possible."""
    if divisions <= 0 or dur <= 0:
        return None
    # Standard note types relative to quarter = divisions
    candidates = [
        ("whole", 4.0),
        ("half", 2.0),
        ("quarter", 1.0),
        ("eighth", 0.5),
        ("16th", 0.25),
        ("32nd", 0.125),
    ]
    for ntype, mult in candidates:
        base = mult * divisions
        if abs(dur - base) < 1e-6:
            return (ntype, 0)
        if abs(dur - base * 1.5) < 1e-6:
            return (ntype, 1)
    return None


def _decompose_rest_durations(total_dur: int, divisions: int) -> list[tuple[int, str, int]]:
    """Decompose a positive division duration into valid standard rest (dur, type, dots) pieces."""
    if total_dur <= 0 or divisions <= 0:
        return []
    # Build descending list of exact integer division values for standard note/dotted types
    units: list[tuple[int, str, int]] = []
    for ntype, mult in [
        ("whole", 4.0),
        ("half", 2.0),
        ("quarter", 1.0),
        ("eighth", 0.5),
        ("16th", 0.25),
        ("32nd", 0.125),
    ]:
        base = mult * divisions
        if base >= 1 and abs(base - round(base)) < 1e-6:
            b_int = int(round(base))
            units.append((b_int, ntype, 0))
            dotted = base * 1.5
            if abs(dotted - round(dotted)) < 1e-6:
                units.append((int(round(dotted)), ntype, 1))
    units.sort(key=lambda u: u[0], reverse=True)

    result: list[tuple[int, str, int]] = []
    rem = total_dur
    while rem > 0:
        matched = False
        for u_dur, ntype, dots in units:
            if u_dur <= rem:
                result.append((u_dur, ntype, dots))
                rem -= u_dur
                matched = True
                break
        if not matched:
            # Smallest fallback remainder
            result.append((rem, "32nd", 0))
            break
    return result


def _make_rest_element(dur: int, ntype: str, dots: int, voice: str, staff: str) -> ET.Element:
    note = ET.Element("note")
    ET.SubElement(note, "rest")
    ET.SubElement(note, "duration").text = str(dur)
    ET.SubElement(note, "voice").text = voice
    ET.SubElement(note, "type").text = ntype
    for _ in range(dots):
        ET.SubElement(note, "dot")
    ET.SubElement(note, "staff").text = staff
    return note


def _set_note_duration_and_type(note_el: ET.Element, new_dur: int, divisions: int) -> None:
    """Update <duration>, <type>, and <dot> on a note element cleanly."""
    dur_el = note_el.find("duration")
    if dur_el is None:
        dur_el = ET.SubElement(note_el, "duration")
    dur_el.text = str(new_dur)

    mapped = _duration_to_type_and_dots(new_dur, divisions)
    if mapped is not None:
        ntype, dots = mapped
        type_el = note_el.find("type")
        if type_el is None:
            type_el = ET.SubElement(note_el, "type")
        type_el.text = ntype
        for old_dot in list(note_el.findall("dot")):
            note_el.remove(old_dot)
        if dots > 0:
            children = list(note_el)
            idx = children.index(type_el) + 1 if type_el in children else len(children)
            for _ in range(dots):
                note_el.insert(idx, ET.Element("dot"))


def _strip_tuplet_from_note(note_el: ET.Element) -> None:
    """Remove <time-modification> and <notations><tuplet/></notations> from a note."""
    tm = note_el.find("time-modification")
    if tm is not None:
        note_el.remove(tm)
    notations = note_el.find("notations")
    if notations is not None:
        for tup in list(notations.findall("tuplet")):
            notations.remove(tup)
        if len(list(notations)) == 0:
            note_el.remove(notations)


def _add_triplet_to_note(note_el: ET.Element, tuplet_marker: str | None = None) -> None:
    """Attach 3:2 <time-modification> and optional <tuplet type='start'|'stop'/> to a note."""
    if note_el.find("time-modification") is None:
        tm = ET.Element("time-modification")
        ET.SubElement(tm, "actual-notes").text = "3"
        ET.SubElement(tm, "normal-notes").text = "2"
        # Insert after <type> / <dot> per MusicXML schema ordering
        children = list(note_el)
        insert_idx = len(children)
        for idx, ch in enumerate(children):
            if ch.tag in ("type", "dot"):
                insert_idx = idx + 1
        note_el.insert(insert_idx, tm)

    if tuplet_marker in ("start", "stop"):
        notations = note_el.find("notations")
        if notations is None:
            notations = ET.SubElement(note_el, "notations")
        for existing in list(notations.findall("tuplet")):
            notations.remove(existing)
        ET.SubElement(notations, "tuplet", {"type": tuplet_marker})


def _repair_measure_timing(root: ET.Element) -> int:
    """Repair MusicXML measure durations, missed 3:2 triplets, broken singleton tuplets, and voice gaps.

    Ensures every measure's voices match the nominal time signature cleanly so notation editors
    (MuseScore, Dorico, Sibelius, Finale) open every measure as regular and 100% editable.
    """
    measures_repaired = 0

    for part in root.findall("part"):
        measures = list(part.findall("measure"))
        if not measures:
            continue

        divisions = 12
        beats = 4
        beat_type = 4

        # Check whether the score uses 3:2 triplets anywhere (helps confirm missed-triplet bars)
        score_has_triplets = any(
            tm.findtext("actual-notes") == "3" and tm.findtext("normal-notes") == "2"
            for tm in part.findall(".//time-modification")
        )

        for m_idx, measure in enumerate(measures):
            div_el = measure.find("attributes/divisions")
            if div_el is not None and div_el.text:
                divisions = max(1, int(div_el.text.strip()))
            t_el = measure.find("attributes/time")
            if t_el is not None:
                b_txt = t_el.findtext("beats")
                bt_txt = t_el.findtext("beat-type")
                if b_txt and bt_txt and b_txt.isdigit() and bt_txt.isdigit():
                    beats = int(b_txt)
                    beat_type = int(bt_txt)

            expected_dur = int(round(beats * (4.0 / beat_type) * divisions))
            beat_dur = max(1, int(round((4.0 / beat_type) * divisions)))
            if expected_dur <= 0:
                continue

            # Partition measure elements into header/trailing metadata vs sequential voice segments.
            # Each segment starts at cursor=0 (after a <backup>) and holds items belonging to one voice.
            prefix_items: list[ET.Element] = []
            suffix_items: list[ET.Element] = []
            segments: list[list[ET.Element]] = []
            current_seg: list[ET.Element] = []
            seen_musical_event = False

            for ch in list(measure):
                if ch.tag in ("note", "forward"):
                    seen_musical_event = True
                    current_seg.append(ch)
                elif ch.tag == "backup":
                    if current_seg:
                        segments.append(current_seg)
                        current_seg = []
                elif ch.tag == "barline":
                    suffix_items.append(ch)
                else:
                    if not seen_musical_event:
                        prefix_items.append(ch)
                    else:
                        current_seg.append(ch)
            if current_seg:
                segments.append(current_seg)

            if not segments:
                continue

            repaired_this_measure = False
            is_pickup_edge = (m_idx == 0) or (m_idx == len(measures) - 1)

            def _group_events(seg: list[ET.Element]) -> list[tuple[str, list[ET.Element]]]:
                """Group primary notes with their trailing <chord/> notes, plus forward/other items."""
                evts: list[tuple[str, list[ET.Element]]] = []
                for el in seg:
                    if el.tag == "note":
                        if el.find("chord") is not None and evts and evts[-1][0] == "note":
                            evts[-1][1].append(el)
                        elif el.find("grace") is not None:
                            evts.append(("grace", [el]))
                        else:
                            evts.append(("note", [el]))
                    elif el.tag == "forward":
                        evts.append(("forward", [el]))
                    else:
                        evts.append(("other", [el]))
                return evts

            def _segment_voice_and_staff(seg: list[ET.Element], seg_idx: int) -> tuple[str, str]:
                for el in seg:
                    if el.tag == "note":
                        v = (el.findtext("voice") or str(seg_idx + 1)).strip()
                        s = (el.findtext("staff") or "1").strip()
                        return v, s
                return str(seg_idx + 1), "1"

            def _events_total_dur(evts: list[tuple[str, list[ET.Element]]]) -> int:
                total = 0
                for kind, els in evts:
                    if kind in ("note", "forward"):
                        total += int(els[0].findtext("duration") or 0)
                return total

            new_segments: list[list[ET.Element]] = []

            for seg_idx, seg in enumerate(segments):
                evts = _group_events(seg)
                voice_id, staff_id = _segment_voice_and_staff(seg, seg_idx)

                # --- Pass A: Missed 3:2 triplet overfilled voice (total == 1.5 * expected_dur) ---
                note_evts = [els for kind, els in evts if kind == "note"]
                has_forward = any(kind == "forward" for kind, _ in evts)
                note_sum = sum(int(els[0].findtext("duration") or 0) for els in note_evts)
                has_any_tm = any(els[0].find("time-modification") is not None for els in note_evts)

                if (
                    not has_forward
                    and not has_any_tm
                    and note_evts
                    and note_sum * 2 == expected_dur * 3
                    and expected_dur % 3 == 0
                    and all(int(els[0].findtext("duration") or 0) % 3 == 0 for els in note_evts)
                    and (score_has_triplets or len(note_evts) >= 3)
                ):
                    beat_acc = 0
                    for idx_n, els in enumerate(note_evts):
                        old_d = int(els[0].findtext("duration") or 0)
                        new_d = (old_d * 2) // 3
                        marker: str | None = None
                        if beat_acc == 0:
                            marker = "start"
                        beat_acc += new_d
                        if beat_acc >= beat_dur or idx_n == len(note_evts) - 1:
                            if marker == "start":
                                marker = None  # Don't mark a single-note group
                            else:
                                marker = "stop"
                            beat_acc = 0
                        for note_el in els:
                            dur_el = note_el.find("duration")
                            if dur_el is not None:
                                dur_el.text = str(new_d)
                            _add_triplet_to_note(note_el, marker if note_el is els[0] else None)
                    repaired_this_measure = True

                # --- Pass B: If a secondary voice had <forward> padding that pushed it over expected_dur
                #     while its own notes alone equal expected_dur (like M4 Voice 2), drop the spurious forwards ---
                total_dur = _events_total_dur(evts)
                if total_dur > expected_dur and has_forward and note_sum <= expected_dur:
                    evts = [(k, els) for k, els in evts if k != "forward"]
                    repaired_this_measure = True

                # --- Pass C: Detect & unwrap broken singleton/incomplete tuplets (like M7 Voice 2) ---
                # Walk contiguous runs of note events that carry <time-modification>
                run_start: int | None = None
                for i in range(len(evts) + 1):
                    in_tm = (
                        i < len(evts)
                        and evts[i][0] == "note"
                        and evts[i][1][0].find("time-modification") is not None
                    )
                    if in_tm and run_start is None:
                        run_start = i
                    elif not in_tm and run_start is not None:
                        run_evts = [evts[j][1] for j in range(run_start, i)]
                        run_dur = sum(int(els[0].findtext("duration") or 0) for els in run_evts)
                        # A valid tuplet group must have >= 2 notes and align to a clean beat multiple
                        is_broken = (len(run_evts) == 1) or (run_dur % (beat_dur // 2 if beat_dur % 2 == 0 else beat_dur) != 0)
                        if is_broken:
                            cur_total = _events_total_dur(evts)
                            missing = expected_dur - cur_total
                            for idx_r, els in enumerate(run_evts):
                                old_d = int(els[0].findtext("duration") or 0)
                                # If single broken tuplet at end of an underfilled voice, snap to fill cleanly
                                if (
                                    len(run_evts) == 1
                                    and i == len(evts)
                                    and missing > 0
                                    and _duration_to_type_and_dots(old_d + missing, divisions) is not None
                                ):
                                    target_d = old_d + missing
                                else:
                                    # Restore untupleted duration from actual/normal ratio
                                    tm = els[0].find("time-modification")
                                    act = int((tm.findtext("actual-notes") if tm is not None else "3") or "3")
                                    norm = int((tm.findtext("normal-notes") if tm is not None else "2") or "2")
                                    target_d = max(1, int(round(old_d * act / max(1, norm))))
                                for note_el in els:
                                    _strip_tuplet_from_note(note_el)
                                    _set_note_duration_and_type(note_el, target_d, divisions)
                            repaired_this_measure = True
                        run_start = None

                # --- Pass D: Convert internal <forward> gaps into explicit editable <rest> notes ---
                converted_evts: list[tuple[str, list[ET.Element]]] = []
                for kind, els in evts:
                    if kind == "forward":
                        f_dur = int(els[0].findtext("duration") or 0)
                        if f_dur > 0:
                            for r_dur, r_type, r_dots in _decompose_rest_durations(f_dur, divisions):
                                rest_el = _make_rest_element(r_dur, r_type, r_dots, voice_id, staff_id)
                                converted_evts.append(("note", [rest_el]))
                            repaired_this_measure = True
                    else:
                        converted_evts.append((kind, els))
                evts = converted_evts

                # --- Pass E: Trim any remaining overflow OR pad underfilled voices with explicit rests ---
                cur_total = _events_total_dur(evts)
                if cur_total > expected_dur:
                    # Trim tail notes so measure never becomes a locked irregular bar
                    excess = cur_total - expected_dur
                    for idx_e in range(len(evts) - 1, -1, -1):
                        if excess <= 0:
                            break
                        kind, els = evts[idx_e]
                        if kind != "note":
                            continue
                        d = int(els[0].findtext("duration") or 0)
                        if d <= excess:
                            evts.pop(idx_e)
                            excess -= d
                            repaired_this_measure = True
                        else:
                            new_d = d - excess
                            for note_el in els:
                                _strip_tuplet_from_note(note_el)
                                _set_note_duration_and_type(note_el, new_d, divisions)
                            excess = 0
                            repaired_this_measure = True
                elif cur_total < expected_dur and (not is_pickup_edge or seg_idx > 0):
                    # Pad underfilled voice to exact expected_dur with clean rests
                    missing = expected_dur - cur_total
                    for r_dur, r_type, r_dots in _decompose_rest_durations(missing, divisions):
                        rest_el = _make_rest_element(r_dur, r_type, r_dots, voice_id, staff_id)
                        evts.append(("note", [rest_el]))
                    repaired_this_measure = True

                rebuilt_seg: list[ET.Element] = []
                for _, els in evts:
                    rebuilt_seg.extend(els)
                if rebuilt_seg:
                    new_segments.append(rebuilt_seg)

            if repaired_this_measure:
                measures_repaired += 1
                # Rebuild measure children cleanly with exact <backup> cursors between voices
                for ch in list(measure):
                    measure.remove(ch)
                for el in prefix_items:
                    measure.append(el)
                for seg_i, seg in enumerate(new_segments):
                    if seg_i > 0:
                        prev_dur = 0
                        for el in new_segments[seg_i - 1]:
                            if el.tag == "note" and el.find("chord") is None and el.find("grace") is None:
                                prev_dur += int(el.findtext("duration") or 0)
                            elif el.tag == "forward":
                                prev_dur += int(el.findtext("duration") or 0)
                        if prev_dur > 0:
                            bkp = ET.Element("backup")
                            ET.SubElement(bkp, "duration").text = str(prev_dur)
                            measure.append(bkp)
                    for el in seg:
                        measure.append(el)
                for el in suffix_items:
                    measure.append(el)

    return measures_repaired


def clean_musicxml(
    input_xml_path: Path,
    output_xml_path: Path,
    accidental_mode: AccidentalMode = "smart",
    key_fifths_override: int | None = None,
    fix_clef_flips: bool = True,
    repair_timing: bool = True,
) -> CleanReport:
    """Clean a raw OMR MusicXML file and write the repaired MusicXML to output_xml_path."""
    tree = ET.parse(input_xml_path)
    root = tree.getroot()

    detected_fifths = _detect_primary_fifths(root)
    applied_fifths = detected_fifths if key_fifths_override is None else max(-7, min(7, int(key_fifths_override)))

    clef_flips_fixed = _fix_spurious_clef_octave_flips(root) if fix_clef_flips else 0
    measures_repaired = _repair_measure_timing(root) if repair_timing else 0

    if key_fifths_override is not None:
        _apply_key_override(root, applied_fifths)

    accidentals_cleaned = 0
    fingering_noise_detected = False

    if accidental_mode == "strict_key":
        # Conform every note strictly to the active key signature
        for part in root.findall("part"):
            key_alters = key_alters_for_fifths(applied_fifths)
            for measure in part.findall("measure"):
                for k in measure.findall(".//key/fifths"):
                    if k.text is not None:
                        key_alters = key_alters_for_fifths(int(k.text.strip()))
                for note in measure.findall("note"):
                    pitch_el = note.find("pitch")
                    if pitch_el is None:
                        continue
                    step = (pitch_el.findtext("step") or "").strip()
                    alter_txt = pitch_el.findtext("alter")
                    cur_alter = int(alter_txt.strip()) if alter_txt else 0
                    key_alter = key_alters.get(step, 0)
                    if cur_alter != key_alter:
                        _set_pitch_alter(pitch_el, key_alter)
                        accidentals_cleaned += 1
        _recompute_printed_accidentals(root)

    elif accidental_mode == "smart":
        # Analyze accidental patterns across the score to detect fingering-digit hallucinations
        # while preserving legitimate key-consistent chromatic accidentals (e.g., C# in G major).
        key_alters = key_alters_for_fifths(applied_fifths)

        flat_steps: Counter[str] = Counter()
        sharp_steps: Counter[str] = Counter()
        natural_cancels_key = 0
        key_altered_step_total = 0

        for part in root.findall("part"):
            cur_key = dict(key_alters)
            for measure in part.findall("measure"):
                for k in measure.findall(".//key/fifths"):
                    if k.text is not None:
                        cur_key = key_alters_for_fifths(int(k.text.strip()))
                for note in measure.findall("note"):
                    pitch_el = note.find("pitch")
                    if pitch_el is None:
                        continue
                    step = (pitch_el.findtext("step") or "").strip()
                    alter_txt = pitch_el.findtext("alter")
                    alter = int(alter_txt.strip()) if alter_txt else 0
                    k_alt = cur_key.get(step, 0)
                    if k_alt != 0:
                        key_altered_step_total += 1
                    if alter == -1 and k_alt != -1:
                        flat_steps[step] += 1
                    elif alter == 1 and k_alt != 1:
                        sharp_steps[step] += 1
                    elif alter == 0 and k_alt != 0:
                        natural_cancels_key += 1

        flat_count = sum(flat_steps.values())
        sharp_count = sum(sharp_steps.values())

        scrub_flats = False
        scrub_sharps = False
        scrub_key_naturals = False

        if applied_fifths >= 1:
            # Sharp key (e.g. G, D, A, E major): flats like Gb/Db/Cb/Fb or scattered flats
            # across 3+ letter names strongly indicate fingering digits (1/2/3) misread as flats.
            improbable_flats = sum(flat_steps[s] for s in ("G", "D", "C", "F"))
            if (
                improbable_flats >= 2
                or (flat_count >= 5 and len(flat_steps) >= 3)
                or (flat_count >= 4 and flat_count > 2 * sharp_count)
            ):
                fingering_noise_detected = True
                scrub_flats = True
            if fingering_noise_detected and (
                natural_cancels_key >= 4
                or (key_altered_step_total >= 6 and natural_cancels_key / key_altered_step_total >= 0.25)
            ):
                scrub_key_naturals = True

        elif applied_fifths <= -1:
            # Flat key (e.g. F, Bb, Eb, Ab major): symmetric check for fingering noise on sharps
            improbable_sharps = sum(sharp_steps[s] for s in ("A", "D", "E", "B"))
            if (
                improbable_sharps >= 2
                or (sharp_count >= 5 and len(sharp_steps) >= 3)
                or (sharp_count >= 4 and sharp_count > 2 * flat_count)
            ):
                fingering_noise_detected = True
                scrub_sharps = True
            if fingering_noise_detected and (
                natural_cancels_key >= 4
                or (key_altered_step_total >= 6 and natural_cancels_key / key_altered_step_total >= 0.25)
            ):
                scrub_key_naturals = True

        else:
            # C major / A minor (0 sharps/flats): fingering digits 1/2/3 heavily bias toward flats
            improbable_flats = sum(flat_steps[s] for s in ("C", "F", "G", "D"))
            if improbable_flats >= 2 and flat_count >= 6 and len(flat_steps) >= 4:
                fingering_noise_detected = True
                scrub_flats = True

        # Apply targeted cleanup while preserving legitimate key-consistent accidentals
        for part in root.findall("part"):
            cur_key = key_alters_for_fifths(applied_fifths)
            for measure in part.findall("measure"):
                for k in measure.findall(".//key/fifths"):
                    if k.text is not None:
                        cur_key = key_alters_for_fifths(int(k.text.strip()))
                for note in measure.findall("note"):
                    pitch_el = note.find("pitch")
                    if pitch_el is None:
                        continue
                    step = (pitch_el.findtext("step") or "").strip()
                    alter_txt = pitch_el.findtext("alter")
                    alter = int(alter_txt.strip()) if alter_txt else 0
                    k_alt = cur_key.get(step, 0)

                    # Always fix impossible enharmonic spellings (Cb/Fb in sharp keys, E#/B# in flat/low-sharp keys)
                    if applied_fifths >= 1 and alter == -1 and step in ("C", "F"):
                        _set_pitch_alter(pitch_el, k_alt)
                        accidentals_cleaned += 1
                        continue
                    if applied_fifths <= 2 and alter == 1 and step in ("E", "B"):
                        _set_pitch_alter(pitch_el, k_alt)
                        accidentals_cleaned += 1
                        continue

                    if scrub_flats and alter == -1 and k_alt != -1:
                        _set_pitch_alter(pitch_el, k_alt)
                        accidentals_cleaned += 1
                    elif scrub_sharps and alter == 1 and k_alt != 1:
                        _set_pitch_alter(pitch_el, k_alt)
                        accidentals_cleaned += 1
                    elif scrub_key_naturals and alter == 0 and k_alt != 0:
                        _set_pitch_alter(pitch_el, k_alt)
                        accidentals_cleaned += 1

        _recompute_printed_accidentals(root)

    else:
        # raw mode: only recompute accidentals if key override was applied
        if key_fifths_override is not None:
            _recompute_printed_accidentals(root)

    output_xml_path.parent.mkdir(parents=True, exist_ok=True)
    tree.write(str(output_xml_path), encoding="utf-8", xml_declaration=True)

    return CleanReport(
        accidental_mode=accidental_mode,
        detected_fifths=detected_fifths,
        applied_fifths=applied_fifths,
        clef_octave_flips_fixed=clef_flips_fixed,
        accidentals_cleaned=accidentals_cleaned,
        measures_repaired=measures_repaired,
        fingering_noise_detected=fingering_noise_detected,
    )
