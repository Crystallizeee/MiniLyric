"""Unit tests for desktop/lrc_parser.py."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lrc_parser import (  # noqa: E402
    clean_channel_name,
    find_active_line_index,
    is_instrumental_title,
    parse_lrc,
    romanize_hangul,
    sanitize_track_info,
    strip_emojis,
    strip_noise_tags,
)
from lyrics_service import pick_best_candidate  # noqa: E402


class TestLrcParser(unittest.TestCase):
    def test_parse_lrc_timestamps_metadata_and_sort(self) -> None:
        sample = "\n".join([
            "[ar: Yoasobi]",
            "[ti: Idol]",
            "[al: The Book 3]",
            "[offset: -250]",
            "[01:05.500][00:12.00]Reff line",
            "[00:05]First line",
            "[00:30.25]Middle line",
        ])
        parsed = parse_lrc(sample)
        self.assertTrue(parsed["is_synced"])
        self.assertEqual(parsed["offset_ms"], -250)
        self.assertEqual(parsed["metadata"]["ar"], "Yoasobi")
        self.assertEqual(parsed["metadata"]["ti"], "Idol")
        self.assertEqual(parsed["metadata"]["al"], "The Book 3")

        lines = parsed["lines"]
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[0], {"time": 5.0, "text": "First line"})
        self.assertEqual(lines[1], {"time": 12.0, "text": "Reff line"})
        self.assertEqual(lines[2], {"time": 30.25, "text": "Middle line"})
        self.assertEqual(lines[3], {"time": 65.5, "text": "Reff line"})

    def test_parse_lrc_empty_and_plain(self) -> None:
        self.assertEqual(
            parse_lrc(""),
            {"lines": [], "is_synced": False, "offset_ms": 0, "metadata": {"offsetMs": 0}},
        )
        self.assertEqual(
            parse_lrc("Just plain lyrics\nLine two"),
            {"lines": [], "is_synced": False, "offset_ms": 0, "metadata": {"offsetMs": 0}},
        )

    def test_find_active_line_index(self) -> None:
        lines = [
            {"time": 5.0, "text": "A"},
            {"time": 10.0, "text": "B"},
            {"time": 20.0, "text": "C"},
        ]
        self.assertEqual(find_active_line_index([], 10.0), -1)
        self.assertEqual(find_active_line_index(lines, 4.99), -1)
        self.assertEqual(find_active_line_index(lines, 5.0), 0)
        self.assertEqual(find_active_line_index(lines, 9.99), 0)
        self.assertEqual(find_active_line_index(lines, 10.0), 1)
        self.assertEqual(find_active_line_index(lines, 19.5), 1)
        self.assertEqual(find_active_line_index(lines, 20.0), 2)
        self.assertEqual(find_active_line_index(lines, 99.0), 2)

    def test_strip_helpers(self) -> None:
        self.assertEqual(strip_emojis("Hello 🔥🇮🇩 World"), "Hello World")
        self.assertEqual(strip_noise_tags("Song (Official Video) [MV]"), "Song")
        self.assertEqual(clean_channel_name("imase - Topic"), "imase")
        self.assertEqual(clean_channel_name("ArtistVEVO"), "Artist")

    def test_sanitize_track_info(self) -> None:
        res1 = sanitize_track_info(
            "Daft Punk - Instant Crush (Official Video) [4K] (feat. Julian Casablancas)",
            "DaftPunkVEVO",
        )
        self.assertEqual(res1["artist"], "Daft Punk")
        self.assertEqual(res1["title"], "Instant Crush (feat. Julian Casablancas)")
        self.assertEqual(res1["fallback_title"], "Instant Crush")
        self.assertEqual(res1["fallback_artist"], "Daft Punk")

        res2 = sanitize_track_info("Night Dancer [MV] (Lyrics)", "imase - Topic")
        self.assertEqual(res2["artist"], "imase")
        self.assertEqual(res2["title"], "Night Dancer")
        self.assertIsNone(res2["swapped"])
        self.assertEqual(res2["combined_query"], "imase Night Dancer")

        res3 = sanitize_track_info("Ghost - Skinnyfabs 🇮🇩🇮🇩 (Lirik Lagu Terjemahan)", "DeLirik")
        self.assertEqual(res3["artist"], "Ghost")
        self.assertEqual(res3["title"], "Skinnyfabs")
        self.assertEqual(res3["swapped"], {"title": "Ghost", "artist": "Skinnyfabs"})
        self.assertEqual(res3["combined_query"], "Ghost Skinnyfabs")

        res4 = sanitize_track_info("Rumor - Butiran Debu | Cover by Pi7u", "Pi7u")
        self.assertEqual(res4["artist"], "Rumor")
        self.assertEqual(res4["title"], "Butiran Debu")
        self.assertEqual(res4["swapped"], {"title": "Rumor", "artist": "Butiran Debu"})
        self.assertEqual(res4["combined_query"], "Rumor Butiran Debu")

        res5 = sanitize_track_info("Jalan Tikus - YouTube", "Lomba Sihir")
        self.assertEqual(res5["artist"], "Lomba Sihir")
        self.assertEqual(res5["title"], "Jalan Tikus")
        self.assertIsNone(res5["swapped"])
        self.assertEqual(res5["combined_query"], "Lomba Sihir Jalan Tikus")

        res6 = sanitize_track_info("[MV] SISTAR(씨스타)_Touch my body(터치 마이 바디) - YouTube", "")
        self.assertEqual(res6["artist"], "SISTAR")
        self.assertEqual(res6["title"], "Touch my body")
        self.assertEqual(res6["combined_query"], "SISTAR Touch my body")

        res7 = sanitize_track_info("Girls' Generation 소녀시대 'The Boys' MV (KOR Ver.)", "SMTOWN")
        self.assertEqual(res7["artist"], "Girls' Generation")
        self.assertEqual(res7["title"], "The Boys")
        self.assertEqual(res7["combined_query"], "Girls' Generation The Boys")

        res8 = sanitize_track_info("Dwiki CJ - Tinggal Kenangan (Gaby/Caramel Band Cover)", "Dwiki CJ")
        self.assertEqual(res8["artist"], "Dwiki CJ")
        self.assertEqual(res8["title"], "Tinggal Kenangan")

    def test_romanize_hangul(self) -> None:
        self.assertEqual(romanize_hangul("터치 마이 바디"), "teochi mai badi")
        self.assertEqual(romanize_hangul("Touch my body 사랑해"), "Touch my body saranghae")

    def test_is_instrumental_title(self) -> None:
        self.assertTrue(is_instrumental_title("Nina - .Feast (Instrumental)"))
        self.assertTrue(is_instrumental_title("Touch My Body Karaoke Version"))
        self.assertFalse(is_instrumental_title("Touch My Body (Official MV)"))


class TestLyricsService(unittest.TestCase):
    def test_pick_best_candidate_prioritizes_within_15s(self) -> None:
        candidates = [
            {"id": 1, "trackName": "Song", "artistName": "A", "duration": 222, "syncedLyrics": "[00:01]far", "plainLyrics": ""},
            {"id": 2, "trackName": "Song", "artistName": "A", "duration": 210, "syncedLyrics": "[00:01]near", "plainLyrics": ""},
            {"id": 3, "trackName": "Song", "artistName": "A", "duration": 201, "syncedLyrics": "", "plainLyrics": "plain near"},
        ]
        best = pick_best_candidate(candidates, target_duration=200)
        self.assertIsNotNone(best)
        self.assertEqual(best["id"], 2)

        plain_within_15 = [
            {"id": 10, "trackName": "Song", "artistName": "A", "duration": 222, "syncedLyrics": "[00:01]far", "plainLyrics": ""},
            {"id": 11, "trackName": "Song", "artistName": "A", "duration": 212, "syncedLyrics": "", "plainLyrics": "plain"},
        ]
        best_plain = pick_best_candidate(plain_within_15, target_duration=200)
        self.assertIsNotNone(best_plain)
        self.assertEqual(best_plain["id"], 11)

    def test_pick_best_candidate_fallback_over_15s(self) -> None:
        # MV case: 315s vs 293s (22s diff)
        mv_candidates = [
            {"id": 101, "trackName": "Jalan Tikus", "artistName": "Lomba Sihir", "duration": 293, "syncedLyrics": "[00:10]Jalan tikus", "plainLyrics": ""},
        ]
        best_mv = pick_best_candidate(mv_candidates, target_duration=315)
        self.assertIsNotNone(best_mv)
        self.assertEqual(best_mv["id"], 101)

        # Cover case: 235s vs 262s (27s diff), synced prioritized over closer plain
        cover_candidates = [
            {"id": 201, "trackName": "Butiran Debu", "artistName": "Rumor", "duration": 255, "syncedLyrics": "", "plainLyrics": "plain closer"},
            {"id": 202, "trackName": "Butiran Debu", "artistName": "Rumor", "duration": 262, "syncedLyrics": "[00:10]Butiran debu", "plainLyrics": ""},
        ]
        best_cover = pick_best_candidate(cover_candidates, target_duration=235)
        self.assertIsNotNone(best_cover)
        self.assertEqual(best_cover["id"], 202)

        # Beyond 90s safety bound returns None
        too_far = [
            {"id": 301, "trackName": "Song", "artistName": "A", "duration": 400, "syncedLyrics": "[00:10]too far", "plainLyrics": ""},
        ]
        self.assertIsNone(pick_best_candidate(too_far, target_duration=200))

    def test_pick_best_candidate_prioritizes_title_match(self) -> None:
        candidates = [
            {
                "id": 401,
                "trackName": "Kau Harus Mencintaiku",
                "artistName": "Rumor",
                "duration": 230.0,
                "syncedLyrics": "",
                "plainLyrics": "Kau harus mencintaiku",
            },
            {
                "id": 402,
                "trackName": "Butiran Debu",
                "artistName": "Rumor",
                "duration": 262.0,
                "syncedLyrics": "[00:10]Aku terjatuh",
                "plainLyrics": "Aku terjatuh",
            },
        ]
        best = pick_best_candidate(candidates, target_duration=235.0, target_title="Butiran Debu")
        self.assertIsNotNone(best)
        self.assertEqual(best["id"], 402)
        self.assertEqual(best["trackName"], "Butiran Debu")


if __name__ == "__main__":
    unittest.main()
