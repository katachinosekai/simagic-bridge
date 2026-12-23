"""Check the paired GTS RPM palette codec against SimPro capture rows."""

from dataclasses import replace
import unittest

from gts_rpm_matrix import RpmPalette, palette_from_pair, render_matrix


THRESHOLDS = (84, 86, 89, 91, 92, 93, 94, 96, 96)
COLORS = (4, 4, 4, 3, 3, 3, 1, 1, 1)
PALETTE = RpmPalette((10, 9, 8, 7, 6, 5, 4, 3, 3), COLORS, COLORS, True, 96)

# Captured redline-on and redline-off rows from the same SimPro preset.
ACTIVE = bytes.fromhex("""
    4d4d4d45454545454545
    4d4d4d45454545454595
    4d4d4d45454545459595
    3d3d3d35353535959595
    3d3d3d35353595959595
    3d3d3d35359595959595
    1d1d1d15959595959595
    1d1d1d95959595959595
    1d1d1d95959595959595
""")
INACTIVE = bytes.fromhex("""
    45454545454545454545
    45454545454545454595
    45454545454545459595
    35353535353535959595
    35353535353595959595
    35353535359595959595
    15151515959595959595
    15151595959595959595
    15151595959595959595
""")


def profile(matrix, thresholds=THRESHOLDS, redline=96):
    report = bytearray(range(241))
    report[0] = 0x90
    report[41:51] = bytes((*thresholds, redline))
    report[81:171] = matrix
    return bytes(report)


class RpmMatrixTest(unittest.TestCase):
    def test_pair_reveals_normal_colors_under_redline_and_round_trips(self):
        self.assertEqual(palette_from_pair(profile(ACTIVE), profile(INACTIVE)), PALETTE)
        self.assertEqual(render_matrix(PALETTE, THRESHOLDS), ACTIVE)
        self.assertEqual(render_matrix(replace(PALETTE, enabled=False), THRESHOLDS), INACTIVE)

    def test_normal_and_redline_edits_use_independent_wire_modes(self):
        for color, normal_row, redline_prefix in ((5, b"\x55" * 10, b"\x5d" * 3),
                                                   (9, b"\x95" * 10, b"\x9d" * 3)):
            with self.subTest(color=color):
                colors = (color, *COLORS[1:])
                normal = render_matrix(replace(PALETTE, enabled=False, normal=colors), THRESHOLDS)
                redline = render_matrix(replace(PALETTE, redline=colors), THRESHOLDS)
                self.assertEqual(normal, normal_row + INACTIVE[10:])
                self.assertEqual(redline, redline_prefix + ACTIVE[3:])
                self.assertEqual(
                    palette_from_pair(profile(redline), profile(INACTIVE)).redline, colors,
                )

    def test_redline_above_last_stage_uses_one_column(self):
        # Captured at 99% with the first normal LED off.
        matrix = bytes.fromhex("""
            4d959595959595959595
            4d454545454545454595
            4d454545454545459595
            3d353535353535959595
            3d353535353595959595
            3d353535359595959595
            1d151515959595959595
            1d151595959595959595
            1d151595959595959595
        """)
        self.assertEqual(render_matrix(replace(PALETTE, threshold=99, normal=(9, *COLORS[1:])),
                                       THRESHOLDS), matrix)

    def test_tied_stages_retain_the_measured_row_widths(self):
        stages = (86, *THRESHOLDS[1:])
        active = bytes.fromhex("4d4d4d45454545454595 4d4d4d45454545454545") + ACTIVE[20:]
        inactive = INACTIVE[10:20] + INACTIVE[:10] + INACTIVE[20:]
        palette = palette_from_pair(profile(active, stages), profile(inactive, stages))
        self.assertEqual(palette.widths, (9, 10, *PALETTE.widths[2:]))

        # The 97% capture preserved the tie geometry after the first LED was turned off.
        matrix = bytes.fromhex("""
            4d959595959595959595
            4d454545454545454545
            4d454545454545459595
            3d353535353535959595
            3d353535353595959595
            3d353535359595959595
            1d151515959595959595
            1d151595959595959595
            1d151595959595959595
        """)
        self.assertEqual(render_matrix(replace(palette, threshold=97, normal=(9, *COLORS[1:])),
                                       stages), matrix)

    def test_pair_rejects_unmatched_reports_and_irrecoverable_rows(self):
        on, off = profile(ACTIVE), profile(INACTIVE)
        cases = (
            (on[1:], off),
            (b"\x91" + on[1:], off),
            (on, off[:54] + b"\x00" + off[55:]),
            (on, profile(INACTIVE, redline=99)),
            (on, profile(b"\x95" * 10 + INACTIVE[10:])),
            (on, profile(b"\x95" + INACTIVE[1:])),
            (on, profile(INACTIVE[:5] + b"\x55" + INACTIVE[6:])),
            (on[:82] + b"\x5d" + on[83:], off),
            (on[:84] + b"\x55" + on[85:], off),
            (on, on),
            (off, off),
            (profile(ACTIVE, redline=94), profile(INACTIVE, redline=94)),
        )
        for index, (active, inactive) in enumerate(cases):
            with self.subTest(case=index), self.assertRaises(ValueError):
                palette_from_pair(active, inactive)

    def test_renderer_validates_types_shapes_and_ranges(self):
        palettes = (
            replace(PALETTE, widths=PALETTE.widths[:-1]),
            replace(PALETTE, widths=(0, *PALETTE.widths[1:])),
            replace(PALETTE, normal=(0, *COLORS[1:])),
            replace(PALETTE, redline=(10, *COLORS[1:])),
            replace(PALETTE, enabled=1),
            replace(PALETTE, threshold=95),
            replace(PALETTE, threshold=100.0),
            replace(PALETTE, threshold=101),
        )
        for palette in palettes:
            with self.subTest(palette=palette), self.assertRaises(ValueError):
                render_matrix(palette, THRESHOLDS)
        for stages in (THRESHOLDS[:-1], (True, *THRESHOLDS[1:]), (101, *THRESHOLDS[1:])):
            with self.subTest(stages=stages), self.assertRaises(ValueError):
                render_matrix(PALETTE, stages)


if __name__ == "__main__":
    unittest.main()
