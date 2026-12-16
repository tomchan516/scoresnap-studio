"""MusicXML parsing, note-event extraction, editing, transposition, and MIDI generation."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import mido
from music21 import chord as m21_chord
from music21 import converter, instrument, key, meter, note as m21_note, pitch, stream, tempo


INSTRUMENT_GM_PROGRAMS: dict[str, int] = {
    "piano": 0,          # Acoustic Grand Piano
    "electric_piano": 4, # Electric Piano 1 (Rhodes)
    "harpsichord": 6,    # Harpsichord
    "organ": 19,         # Church Organ
    "guitar": 24,        # Acoustic Guitar (nylon)
    "strings": 48,       # String Ensemble 1
    "flute": 73,         # Flute
}


@dataclass
class NoteEvent:
    id: str
    midi: int
    pitch_name: str
    onset_beats: float
    duration_beats: float
    velocity: int
    part_index: int
    staff: int
    measure: int


@dataclass
class ScoreSummary:
    title: str
    tempo_bpm: float
    time_signature: str
    key_signature: str
    parts_count: int
    measures_count: int
    notes_count: int
    total_beats: float
    duration_sec: float


def midi_to_pitch_name(midi_num: int) -> str:
    p = pitch.Pitch(midi=int(max(21, min(108, midi_num))))
    return p.nameWithOctave


def parse_musicxml(musicxml_path: Path, default_bpm: float = 100.0) -> tuple[ScoreSummary, list[NoteEvent]]:
    """Parse MusicXML with music21 and return rich metadata plus flat, editable note events."""
    score = converter.parse(str(musicxml_path))

    # Extract title
    title = "Scanned Sheet Music"
    if score.metadata and score.metadata.title:
        candidate = str(score.metadata.title).strip()
        if candidate and candidate.lower() not in ("music21 fragment", "untitled", "none"):
            title = candidate

    # Extract tempo (fallback to default_bpm if none specified in score)
    detected_bpm = float(default_bpm)
    mm_list = list(score.flatten().getElementsByClass(tempo.MetronomeMark))
    for mm in mm_list:
        if mm.number is not None and 25 <= float(mm.number) <= 280:
            detected_bpm = float(mm.number)
            break

    # Extract time signature
    time_sig_str = "4/4"
    ts_list = list(score.flatten().getElementsByClass(meter.TimeSignature))
    if ts_list:
        time_sig_str = ts_list[0].ratioString

    # Extract key signature (prefer explicit KeySignature, fallback to music21 analysis)
    key_sig_str = "C major"
    ks_list = list(score.flatten().getElementsByClass(key.KeySignature))
    if ks_list:
        try:
            k_obj = ks_list[0].asKey()
            key_sig_str = f"{k_obj.tonic.name} {k_obj.mode}"
        except Exception:
            key_sig_str = f"{ks_list[0].sharps:+d} accidentals"
    else:
        try:
            analyzed = score.analyze("key")
            key_sig_str = f"{analyzed.tonic.name} {analyzed.mode}"
        except Exception:
            pass

    parts = list(score.parts) if score.parts else [score]
    notes: list[NoteEvent] = []
    max_measure = 1
    note_counter = 0

    for part_idx, part in enumerate(parts):
        # Expand ties cleanly so tied notes play as one sustained note instead of re-striking!
        try:
            cleaned_part = part.stripTies(inPlace=False)
        except Exception:
            cleaned_part = part

        flat_part = cleaned_part.flatten()
        # Infer measure numbers cleanly
        measure_offsets: list[tuple[float, int]] = []
        for m in cleaned_part.getElementsByClass(stream.Measure):
            m_num = m.number if isinstance(m.number, int) and m.number > 0 else len(measure_offsets) + 1
            measure_offsets.append((float(m.offset), m_num))
            max_measure = max(max_measure, m_num)

        def _measure_for_offset(off: float) -> int:
            if not measure_offsets:
                return max(1, int(off // 4.0) + 1)
            res = measure_offsets[0][1]
            for m_off, m_num in measure_offsets:
                if m_off <= off + 1e-4:
                    res = m_num
                else:
                    break
            return res

        for elem in flat_part.notes:
            onset = float(elem.offset)
            dur = float(elem.quarterLength)
            if dur <= 0.0:
                continue  # Skip zero-length grace artifacts or handle with short grace duration

            m_num = _measure_for_offset(onset)
            # Subtle musical velocity shaping: slightly emphasize downbeats & melody over bass
            beat_in_bar = onset % 4.0
            base_vel = 88 if part_idx == 0 else 76
            if abs(beat_in_bar) < 0.05:
                base_vel += 10
            elif abs(beat_in_bar - 2.0) < 0.05:
                base_vel += 4

            if elem.volume and elem.volume.velocity is not None:
                vel = int(max(35, min(120, elem.volume.velocity)))
            else:
                vel = int(max(40, min(115, base_vel)))

            staff_num = part_idx + 1
            if isinstance(elem, m21_note.Note):
                midi_val = int(max(21, min(108, elem.pitch.midi)))
                note_counter += 1
                notes.append(
                    NoteEvent(
                        id=f"n{note_counter}",
                        midi=midi_val,
                        pitch_name=elem.pitch.nameWithOctave,
                        onset_beats=round(onset, 4),
                        duration_beats=round(dur, 4),
                        velocity=vel,
                        part_index=part_idx,
                        staff=staff_num,
                        measure=m_num,
                    )
                )
            elif isinstance(elem, m21_chord.Chord):
                for p in elem.pitches:
                    midi_val = int(max(21, min(108, p.midi)))
                    note_counter += 1
                    notes.append(
                        NoteEvent(
                            id=f"n{note_counter}",
                            midi=midi_val,
                            pitch_name=p.nameWithOctave,
                            onset_beats=round(onset, 4),
                            duration_beats=round(dur, 4),
                            velocity=max(40, vel - 4),
                            part_index=part_idx,
                            staff=staff_num,
                            measure=m_num,
                        )
                    )

    notes.sort(key=lambda n: (n.onset_beats, -n.midi, n.part_index))

    total_beats = max((n.onset_beats + n.duration_beats for n in notes), default=4.0)
    duration_sec = round(total_beats * (60.0 / detected_bpm), 3)

    summary = ScoreSummary(
        title=title,
        tempo_bpm=round(detected_bpm, 1),
        time_signature=time_sig_str,
        key_signature=key_sig_str,
        parts_count=max(1, len(parts)),
        measures_count=max_measure,
        notes_count=len(notes),
        total_beats=round(total_beats, 3),
        duration_sec=duration_sec,
    )
    return summary, notes


def export_midi_from_notes(
    notes: list[NoteEvent],
    output_midi_path: Path,
    tempo_bpm: float = 100.0,
    transpose: int = 0,
    instrument_name: str = "piano",
    time_signature: str = "4/4",
) -> Path:
    """Write a clean, expressive multi-track standard MIDI file (Type 1) from NoteEvents."""
    ticks_per_beat = 480
    mid = mido.MidiFile(type=1, ticks_per_beat=ticks_per_beat)

    # Track 0: tempo & time signature meta track
    meta_track = mido.MidiTrack()
    mid.tracks.append(meta_track)
    bpm = max(25.0, min(280.0, float(tempo_bpm)))
    meta_track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm), time=0))

    try:
        num_s, den_s = time_signature.split("/")
        meta_track.append(
            mido.MetaMessage(
                "time_signature",
                numerator=max(1, int(num_s)),
                denominator=max(1, int(den_s)),
                time=0,
            )
        )
    except Exception:
        meta_track.append(mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0))

    program = INSTRUMENT_GM_PROGRAMS.get(instrument_name, 0)

    # Group notes by part_index so piano right/left hands stay on separate MIDI tracks
    parts_map: dict[int, list[NoteEvent]] = {}
    for n in notes:
        parts_map.setdefault(n.part_index, []).append(n)
    if not parts_map:
        parts_map[0] = []

    for channel_idx, part_idx in enumerate(sorted(parts_map.keys())):
        channel = min(15, channel_idx if channel_idx < 9 else channel_idx + 1)  # Skip GM drum ch 9
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.MetaMessage("track_name", name=f"Staff {part_idx + 1}", time=0))
        track.append(mido.Message("program_change", program=program, channel=channel, time=0))

        events: list[tuple[int, int, str, int, int]] = []
        for n in parts_map[part_idx]:
            midi_note = int(max(21, min(108, n.midi + transpose)))
            start_tick = max(0, int(round(n.onset_beats * ticks_per_beat)))
            dur_ticks = max(24, int(round(n.duration_beats * ticks_per_beat)))
            # Slightly shorten sustained note end by 4% for clean articulation before repeated notes
            end_tick = start_tick + max(18, int(round(dur_ticks * 0.96)))
            vel = int(max(20, min(127, n.velocity)))
            # Sort note_off (priority 0) before note_on (priority 1) at the same tick
            events.append((start_tick, 1, "note_on", midi_note, vel))
            events.append((end_tick, 0, "note_off", midi_note, 0))

        events.sort(key=lambda e: (e[0], e[1], e[3]))
        prev_tick = 0
        for tick, _, msg_type, midi_note, vel in events:
            delta = max(0, tick - prev_tick)
            track.append(mido.Message(msg_type, note=midi_note, velocity=vel, channel=channel, time=delta))
            prev_tick = tick

        track.append(mido.MetaMessage("end_of_track", time=0))

    output_midi_path.parent.mkdir(parents=True, exist_ok=True)
    mid.save(str(output_midi_path))
    return output_midi_path


def rebuild_musicxml_from_notes(
    notes: list[NoteEvent],
    output_xml_path: Path,
    title: str = "Scanned Sheet Music",
    tempo_bpm: float = 100.0,
    transpose: int = 0,
    time_signature: str = "4/4",
) -> Path:
    """Rebuild a clean MusicXML score when the user edits notes or transposes in the Studio."""
    score = stream.Score()
    score.insert(0, tempo.MetronomeMark(number=float(tempo_bpm)))

    parts_map: dict[int, list[NoteEvent]] = {}
    for n in notes:
        parts_map.setdefault(n.part_index, []).append(n)
    if not parts_map:
        parts_map[0] = []

    for part_idx in sorted(parts_map.keys()):
        part = stream.Part()
        part.id = f"P{part_idx + 1}"
        part.insert(0, instrument.Piano())
        try:
            part.insert(0, meter.TimeSignature(time_signature))
        except Exception:
            part.insert(0, meter.TimeSignature("4/4"))

        # Group simultaneous notes with identical onset & duration into chords
        grouped: dict[tuple[float, float], list[NoteEvent]] = {}
        for n in parts_map[part_idx]:
            key_t = (round(n.onset_beats, 3), round(n.duration_beats, 3))
            grouped.setdefault(key_t, []).append(n)

        for (onset, dur), grp in sorted(grouped.items()):
            ql = max(0.125, float(dur))
            pitches = [int(max(21, min(108, item.midi + transpose))) for item in grp]
            if len(pitches) == 1:
                el = m21_note.Note(pitches[0], quarterLength=ql)
            else:
                el = m21_chord.Chord(sorted(set(pitches)), quarterLength=ql)
            part.insert(float(onset), el)

        part.makeMeasures(inPlace=True)
        score.insert(0, part)

    output_xml_path.parent.mkdir(parents=True, exist_ok=True)
    score.write("musicxml", fp=str(output_xml_path))
    return output_xml_path


def notes_to_dicts(notes: list[NoteEvent]) -> list[dict[str, Any]]:
    return [asdict(n) for n in notes]


def dicts_to_notes(items: list[dict[str, Any]]) -> list[NoteEvent]:
    result: list[NoteEvent] = []
    for idx, item in enumerate(items):
        midi_val = int(max(21, min(108, int(item["midi"]))))
        result.append(
            NoteEvent(
                id=str(item.get("id") or f"n{idx + 1}"),
                midi=midi_val,
                pitch_name=midi_to_pitch_name(midi_val),
                onset_beats=max(0.0, float(item["onset_beats"])),
                duration_beats=max(0.0625, float(item["duration_beats"])),
                velocity=int(max(20, min(127, int(item.get("velocity", 84))))),
                part_index=int(item.get("part_index", 0)),
                staff=int(item.get("staff", int(item.get("part_index", 0)) + 1)),
                measure=int(item.get("measure", 1)),
            )
        )
    result.sort(key=lambda n: (n.onset_beats, -n.midi, n.part_index))
    return result
