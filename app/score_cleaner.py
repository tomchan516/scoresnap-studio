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


def clean_musicxml(
    input_xml_path: Path,
    output_xml_path: Path,
    accidental_mode: AccidentalMode = "smart",
    key_fifths_override: int | None = None,
    fix_clef_flips: bool = True,
) -> CleanReport:
    """Clean a raw OMR MusicXML file and write the repaired MusicXML to output_xml_path."""
    tree = ET.parse(input_xml_path)
    root = tree.getroot()

    detected_fifths = _detect_primary_fifths(root)
    applied_fifths = detected_fifths if key_fifths_override is None else max(-7, min(7, int(key_fifths_override)))

    clef_flips_fixed = _fix_spurious_clef_octave_flips(root) if fix_clef_flips else 0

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
        fingering_noise_detected=fingering_noise_detected,
    )
