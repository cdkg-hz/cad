"""Tests for sectional clearance against the actual flat geometry and operation order."""
from copy import deepcopy
import math
import unittest

from brake_clearance import evaluate_clearance


def corners(left, bottom, right, top):
    return [[left, bottom], [right, bottom], [right, top], [left, top]]


def bend(identifier, station, *, direction='UP', flip=False, moving_side='right'):
    return dict(id=identifier, points=[[station, 0], [station, 20]], angle=90,
                radius=1, direction=direction, allowance_mm=1.5 * math.pi / 2,
                moving_side=moving_side, flip=flip)


def fixture(*bends):
    def equipment(name, motion, limits):
        return dict(id=name, source=f'fixture {name} drawing rev A', profiles=[
            dict(name=name, motion=motion, kind='solid', polygon=corners(*limits)),
        ])

    spec = dict(source='fixture kinematic datums rev A', position_error_mm=0,
                machine=equipment('frame', 'fixed', (-80, -20, -70, 80)),
                die=equipment('die', 'fixed', (-9, -10, 9, -3)),
                punch=equipment('punch', 'ram', (-2, 0, -1, 8)), steps=[])
    for row in bends:
        poses = [dict(x_mm=0, y_mm=y, rotation_deg=0, ram_y_mm=ram)
                 for y, ram in [(2, 80), (0, 80), (0, 60), (0, 80), (2, 80)]]
        spec['steps'].append(dict(id=row['id'], flip=row['flip'], moving_side=row['moving_side'],
                                  source=f'fixture {row["id"]} motion', poses=poses))
    return spec


class BrakeClearanceTest(unittest.TestCase):
    def evaluate(self, spec, bends, outline=None):
        return evaluate_clearance(spec, expected_bends=bends, thickness_mm=1,
                                  flat_outline=outline or [corners(0, 0, 100, 20)])

    def test_verified_sweep_for_a_complete_bound_section(self):
        bends = [bend('B1', 25)]
        result = self.evaluate(fixture(*bends), bends)
        self.assertEqual(result['status'], 'clear', result)
        self.assertEqual(result['steps'][0]['status'], 'clear')
        self.assertEqual(result['steps'][0]['phases'], ['load', 'form', 'retract', 'unload'])

    def test_ram_body_crosses_sheet_during_stroke(self):
        bends = [bend('B1', 25)]
        spec = fixture(*bends)
        spec['punch']['profiles'][0]['polygon'] = corners(-9, -2, -7, -1)
        # Both endpoints and the midpoint of the downstroke miss the sheet.
        for pose, stroke in zip(spec['steps'][0]['poses'], [7, 5, -5, 7, 7]):
            pose['ram_y_mm'] = stroke
        result = self.evaluate(spec, bends)
        self.assertEqual(result['status'], 'collision', result)
        issue = next(row for row in result['issues'] if row['phase'] == 'form')
        self.assertEqual((issue['bend_id'], issue['equipment'], issue['obstacle']), ('B1', 'punch', 'punch'))
        self.assertTrue(0 < issue['phase_progress'] < .5)
        self.assertTrue(-9 <= issue['xy_mm'][0] <= -7)
        reversed_bends=deepcopy(bends)
        reversed_bends[0]['points'].reverse()
        reversed_bends[0]['moving_side']='left'
        spec['steps'][0]['moving_side']='left'
        self.assertEqual(self.evaluate(spec,reversed_bends)['issues'],result['issues'])

    def test_no_clear_with_missing_machine_profile_or_pose(self):
        bends = [bend('B1', 25)]
        for change in ('profiles', 'pose'):
            spec = fixture(*bends)
            if change == 'profiles':
                spec['machine']['profiles'] = []
            else:
                spec['steps'][0]['poses'][1].pop('ram_y_mm')
            with self.subTest(change=change):
                result = self.evaluate(spec, bends)
                self.assertEqual(result['status'], 'unverified', result)
                self.assertTrue(result['issues'])

    def test_geometry_and_order_must_match_the_work_order(self):
        bends = [bend('B1', 20), bend('B2', 60)]
        spec = fixture(*bends)
        spec['steps'].reverse()
        self.assertEqual(self.evaluate(spec, bends)['status'], 'unverified')
        spec['steps'].reverse()
        with self.subTest('hole-free actual rectangle required'):
            outline = [corners(0, 0, 100, 20), corners(10, 10, 12, 12)]
            self.assertEqual(self.evaluate(spec, bends, outline)['status'], 'unverified')
        with self.subTest('full-length bends required'):
            bends[0]['points'][0][1] = 3
            self.assertEqual(self.evaluate(spec, bends)['status'], 'unverified')

    def test_previous_bend_changes_next_station_clearance(self):
        bends = [bend('B1', 20), bend('B2', 60)]
        spec = fixture(*bends)
        spec['machine']['profiles'][0]['polygon'] = corners(-39.5, 6, -39, 7)
        result = self.evaluate(spec, bends)
        self.assertEqual(result['status'], 'collision', result)
        self.assertTrue(any(issue['bend_id'] == 'B2' and issue['obstacle'] == 'frame'
                            for issue in result['issues']))
        reversed_spec = deepcopy(spec)
        reversed_spec['steps'].reverse()
        clear = self.evaluate(reversed_spec, bends[::-1])
        self.assertEqual(clear['status'], 'clear', clear)

    def test_conservative_envelope_overlap_is_unverified(self):
        bends = [bend('B1', 25)]
        spec = fixture(*bends)
        spec['machine']['profiles'][0].update(kind='envelope', polygon=corners(-10, -.2, -9, .2))
        result = self.evaluate(spec, bends)
        self.assertEqual(result['status'], 'unverified', result)
        self.assertTrue(any(issue['equipment'] == 'machine' for issue in result['issues']))

    def test_flip_must_match_the_plan_and_form_towards_the_punch(self):
        bends = [bend('B1', 25, direction='DOWN', flip=True, moving_side='left')]
        spec = fixture(*bends)
        self.assertEqual(self.evaluate(spec, bends)['status'], 'clear')
        spec['steps'][0]['flip'] = False
        self.assertEqual(self.evaluate(spec, bends)['status'], 'unverified')


if __name__ == '__main__':
    unittest.main()
