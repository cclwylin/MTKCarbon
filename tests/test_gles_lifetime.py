"""Verify captured glIs* packets against responses from the replay object namespace."""

import ctypes as C
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gles_play import Context, Player, Stream


class GLESObjectLifetimeTests(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.player.current = 1
        # A single application name can refer to different objects in each namespace.
        self.ctx = self.player.ctx = SimpleNamespace(
            context=1,
            buffers={},
            fbos={},
            objects={},
            rbos={},
            textures={},
            queries={7: 101},
            samplers={7: 102},
            feedback_objects={7: 103},
            vaos={7: 104},
            check=Mock(),
        )

    def packet(self, result, *, key=7, errors=0):
        packet = struct.pack("<IQII", key, errors, result, 0x0200009F)
        with patch("gles_play._read", return_value=([packet], {})):
            self.player.s = Stream("in-memory")

    def test_namespace_and_return_value(self):
        for op, name, live in (
            (0xCA, "glIsQuery", 101),
            (0xCB, "glIsSampler", 102),
            (0xCD, "glIsTransformFeedback", 103),
            (0x32A, "glIsVertexArray", 104),
        ):
            for actual in (0, 1):
                with self.subTest(op=op, actual=actual):
                    query = Mock(return_value=actual)
                    self.ctx.fn = Mock(return_value=query)
                    self.packet(actual)
                    self.player.gl(op)
                    self.ctx.fn.assert_called_once_with(name, "u", C.c_ubyte)
                    query.assert_called_once_with(live)
                    self.assertEqual(self.player.s.get(), 0x0200009F)
                    self.packet(1 - actual)
                    with self.assertRaisesRegex(ValueError, "expected tag"):
                        self.player.gl(op)

    def test_deleted_name_is_not_passed_to_driver(self):
        self.ctx.queries.clear()
        query = Mock(return_value=0)
        self.ctx.fn = Mock(return_value=query)
        self.packet(0)
        self.player.gl(0xCA)
        query.assert_called_once_with(0)

    def test_array_buffer_first_bind_allocates_once(self):
        key = 0x343A22C0
        packet = struct.pack("<IIQ", 0x8892, key, 0)
        for es3 in (False, True):
            self.ctx.es3 = es3
            self.ctx.bindings = {}
            self.ctx.buffers = {}
            bind = Mock()
            generate = Mock(side_effect=lambda n, p: setattr(p._obj, "value", 42))
            self.ctx.fn = lambda name, fmt: {"glGenBuffers": generate, "glBindBuffer": bind}[name]
            with patch("gles_play._read", return_value=([packet * 2], {})):
                self.player.s = Stream("in-memory")
            self.player.gl(3)
            self.player.gl(3)
            self.assertEqual(self.ctx.buffers, {key: 42})
            self.assertEqual(self.ctx.bindings[0x8892], key)
            generate.assert_called_once()
            self.assertEqual([call.args for call in bind.call_args_list], [(0x8892, 42)] * 2)

    def test_implicit_binding_excludes_indexed_targets_and_recorded_errors(self):
        self.ctx.fn = Mock()
        for op, packet, error in (
            (3, struct.pack("<IIQ", 0x8892, 7, 1), "binding error"),
            (3, struct.pack("<IIQ", 0x8A11, 7, 0), "unbound GLES buffer"),
            (0x90, struct.pack("<IIIQ", 0x8892, 1, 7, 0), "unbound GLES buffer"),
        ):
            with patch("gles_play._read", return_value=([packet], {})):
                self.player.s = Stream("in-memory")
            with self.assertRaisesRegex(ValueError, error):
                self.player.gl(op)
        self.ctx.fn.assert_not_called()

    def test_error_list_rejected_before_dispatch(self):
        self.ctx.fn = Mock()
        self.packet(0, errors=1)
        with self.assertRaisesRegex(ValueError, "object query error"):
            self.player.gl(0xCA)
        self.ctx.fn.assert_not_called()

    def end_query(self, actual, *, target=0x8C2F, errors=(0x502,)):
        packet = struct.pack("<IQ", target, len(errors))
        packet += b"".join(struct.pack("<I", e) for e in errors)
        with patch(
            "gles_play._read",
            return_value=([packet + struct.pack("<I", 0x020000CA)], {}),
        ):
            self.player.s = Stream("in-memory")
        end, error = Mock(), Mock(return_value=actual)
        self.ctx.fn = lambda name, *args: {"glEndQuery": end, "glGetError": error}[name]
        self.player.gl(0xA8)
        end.assert_called_once_with(target)
        if errors:
            error.assert_called_once_with()
        else:
            error.assert_not_called()
        self.ctx.check.assert_called_once_with()
        self.assertEqual(self.player.s.get(), 0x020000CA)

    def test_end_query_after_active_query_deletion(self):
        self.end_query(0x502)

    def test_end_query_success(self):
        self.end_query(0, errors=())

    def test_end_query_requires_matching_driver_error(self):
        for actual in (0, 0x500):
            with (
                self.subTest(actual=actual),
                self.assertRaisesRegex(ValueError, "glEndQuery error mismatch"),
            ):
                self.end_query(actual)

    def test_end_query_rejects_other_recorded_errors(self):
        for target, errors in (
            (0x8C2F, (0x500,)),
            (0x8C2F, (0x502, 0x502)),
            (0x1234, (0x502,)),
        ):
            with (
                self.subTest(target=target, errors=errors),
                self.assertRaisesRegex(ValueError, "recorded glEndQuery error"),
            ):
                self.end_query(errors[0], target=target, errors=errors)


class ElementArrayBindingTests(unittest.TestCase):
    def setUp(self):
        self.player = Player.__new__(Player)
        self.player.current = 1
        self.ctx = self.player.ctx = Context()
        self.ctx.context = 1
        self.ctx.vaos = {1: 81, 2: 82}
        self.ctx.buffers = {4: 41, 5: 52}
        self.driver = Mock()
        self.ctx.fn = lambda name, *_: getattr(self.driver, name)
        self.ctx.check = Mock()

    def packet(self, op, fmt, *values):
        data = struct.pack("<" + fmt + "I", *values, 0x0200003C)
        with patch("gles_play._read", return_value=([data], {})):
            self.player.s = Stream("binding")
        self.player.gl(op)
        self.assertEqual(self.player.s.get(), 0x0200003C)

    def vao(self, name):
        self.packet(0x327, "IQ", name, 0)

    def bind(self, name):
        self.packet(3, "IIQ", 0x8893, name, 0)

    def delete(self, op, *names):
        self.packet(op, "IQQ" + "I" * len(names) + "Q", len(names), 1, len(names), *names, 0)

    def query(self, captured, live):
        def read(pname, result):
            self.assertEqual((pname, len(result)), (0x8895, 1))
            result[0] = live

        self.driver.glGetInteger64v.side_effect = read
        self.packet(0xB8, "IQQQq", 0x8895, 1, 0, 1, captured)

    def test_deletion_only_detaches_the_bound_vao(self):
        self.vao(1)
        self.bind(4)
        self.vao(2)
        self.bind(5)
        self.vao(1)
        self.delete(28, 4, 5)
        self.assertEqual(self.ctx.buffers, {})
        self.query(0, 0)
        self.vao(2)
        self.query(5, 52)
        with self.assertRaisesRegex(ValueError, "mismatch"):
            self.query(5, 0)
        with self.assertRaisesRegex(ValueError, "unexpected element"):
            self.query(4, 52)
        self.delete(0x328, 2)
        self.assertNotIn(2, self.ctx.retained_elements)
        self.query(0, 0)

    def test_reuse_does_not_replace_a_retained_buffer(self):
        self.bind(4)
        self.vao(1)
        self.delete(28, 4)
        self.ctx.buffers[4] = 61
        self.bind(4)
        self.query(4, 61)
        self.delete(0x328, 0)
        self.vao(2)
        self.delete(28, 4)
        self.ctx.buffers[4] = 71
        self.vao(1)
        self.query(4, 61)
        self.vao(0)
        self.query(4, 41)
        with self.assertRaisesRegex(ValueError, "mismatch"):
            self.query(4, 61)
        self.delete(28, 4)
        self.query(4, 41)
        self.bind(5)
        self.query(5, 52)
        self.bind(0)
        self.query(0, 0)


class UngeneratedNameTests(unittest.TestCase):
    cases = (
        (0x8E, "glBeginQuery", "queries", (0x8C2F,)),
        (0x92, "glBindSampler", "samplers", (0,)),
        (0x93, "glBindTransformFeedback", "feedback_objects", (0x8E22,)),
        (0x327, "glBindVertexArray", "vaos", ()),
    )

    def setup_call(self, case, *, key=0xFFFFFFFE, errors=(0x502,), observed=0x502,
                   recorded=0x502, prefix=None):
        op, fn, namespace, args = case
        if prefix is not None:
            args = prefix
        self.call = Mock()
        self.is_obj = Mock(return_value=0)
        self.get_error = Mock(return_value=observed)
        functions = {fn: self.call, "glGetError": self.get_error,
                     fn.replace("Begin", "Is").replace("Bind", "Is"): self.is_obj}
        self.p = Player.__new__(Player)
        self.p.current = 1
        self.c = self.p.ctx = SimpleNamespace(
            context=1, check=Mock(), bind_array=Mock(), query_targets={7: 0x8C88},
            fn=lambda name, *rest: functions[name],
        )
        self.objects = {7: 0xFFFFFFFF}
        setattr(self.c, namespace, self.objects)
        wire = struct.pack("<" + "I" * (len(args) + 1) + "Q", *args, key, len(errors))
        wire += b"".join(struct.pack("<I", e) for e in errors)
        wire += struct.pack("<IQI", 0x0200003C, 0, recorded)
        with patch("gles_play._read", return_value=([wire], {})):
            self.p.s = Stream("in-memory")

    def test_invalid_name_preserves_bindings_and_command_alignment(self):
        for case in self.cases:
            with self.subTest(fn=case[1]):
                self.setup_call(case)
                self.p.gl(case[0])
                self.call.assert_called_once_with(*case[3], 0xFFFFFFFD)
                self.assertEqual(self.objects, {7: 0xFFFFFFFF})
                self.assertEqual(self.c.query_targets, {7: 0x8C88})
                self.c.bind_array.assert_not_called()
                self.assertEqual(self.c.check.call_count, 2)
                self.get_error.assert_called_once_with()
                self.assertEqual(self.p.s.get("IQI"), (0x0200003C, 0, 0x502))

    def test_reject_unknown_names_without_matching_wire_error(self):
        for change in (dict(errors=()), dict(errors=(0x501,)), dict(errors=(0x502, 0x502)),
                       dict(recorded=0), dict(key=7), dict(key=0), dict(prefix=(0x8C88,))):
            with self.subTest(change=change):
                self.setup_call(self.cases[0], **change)
                with self.assertRaises(ValueError):
                    self.p.gl(0x8E)
                self.call.assert_not_called()

    def test_wrong_or_preexisting_driver_error_is_not_a_match(self):
        for result in (0, 0x500):
            self.setup_call(self.cases[0], observed=result)
            with self.assertRaisesRegex(ValueError, "glBeginQuery error mismatch"):
                self.p.gl(0x8E)
        self.setup_call(self.cases[0])
        self.c.check.side_effect = ValueError("prior error")
        with self.assertRaisesRegex(ValueError, "prior error"):
            self.p.gl(0x8E)
        self.call.assert_not_called()

    def test_valid_generated_names_use_the_live_mapping(self):
        for case in self.cases:
            with self.subTest(fn=case[1]):
                self.setup_call(case, key=7, errors=(), recorded=0)
                self.p.gl(case[0])
                self.call.assert_called_once_with(*case[3], 0xFFFFFFFF)
                self.is_obj.assert_not_called()
                if case[0] == 0x327:
                    self.c.bind_array.assert_called_once_with(7)
                if case[0] == 0x8E:
                    self.assertEqual(self.c.query_targets, {7: 0x8C2F})


class DeleteActiveFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.p = Player.__new__(Player)
        self.p.current = 1
        self.deleted = []
        self.error = Mock(return_value=0x502)
        functions = {
            "glDeleteTransformFeedbacks": lambda n, ids: self.deleted.append(list(ids)),
            "glGetError": self.error,
        }
        self.c = self.p.ctx = SimpleNamespace(
            context=1, check=Mock(), feedback_objects={7: 21, 8: 22},
            feedback_slots={(21, 0): (5, 17), (22, 0): (6, 18)},
            binding=Mock(side_effect={0x8E25: 21, 0x8E24: 1}.__getitem__),
            fn=lambda name, *rest: functions[name],
        )

    def replay(self, key=7, errors=(0x502,), recorded=0x502, extra=()):
        count = 1 + len(extra)
        wire = struct.pack(f"<IQQ{count}IQ", count, 0x1234, count, key, *extra, len(errors))
        wire += b"".join(struct.pack("<I", e) for e in errors)
        wire += struct.pack("<IQI", 0x0200003C, 0, recorded)
        with patch("gles_play._read", return_value=([wire], {})):
            self.p.s = Stream("in-memory")
        self.p.gl(0xA2)
        self.assertEqual(self.p.s.get("IQI"), (0x0200003C, 0, recorded))

    def test_failed_then_successful_deletion(self):
        self.replay()
        self.assertEqual(self.c.feedback_objects, {7: 21, 8: 22})
        self.assertEqual(self.c.feedback_slots[(21, 0)], (5, 17))
        self.error.return_value = 0
        self.replay(errors=(), recorded=0)
        self.assertEqual(self.deleted, [[21], [21]])
        self.assertEqual(self.c.feedback_objects, {8: 22})
        self.assertEqual(self.c.feedback_slots, {(22, 0): (6, 18)})

    def test_invalid_error_or_unbound_object(self):
        for change in ({"errors": (0x501,)}, {"errors": (0x502, 0x502)},
                       {"key": 8}, {"key": 9}, {"recorded": 0}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.replay(**change)
        self.assertEqual(self.deleted, [])

    def test_failed_deletion_requires_driver_match(self):
        self.error.return_value = 0
        with self.assertRaisesRegex(ValueError, "glDeleteTransformFeedbacks error mismatch"):
            self.replay()
        self.assertEqual(self.c.feedback_objects[7], 21)
        self.assertIn((21, 0), self.c.feedback_slots)

    def test_failed_multi_delete_cannot_modify_the_second_object(self):
        self.replay(extra=(8,))
        self.assertEqual(self.deleted, [[21, 22]])
        self.assertEqual(self.c.feedback_objects, {7: 21, 8: 22})
        self.assertEqual(self.c.feedback_slots, {(21, 0): (5, 17), (22, 0): (6, 18)})
        for extra in ((7,), (9,), (8, 7)):
            with self.assertRaises(ValueError):
                self.replay(extra=extra)
        self.assertEqual(len(self.deleted), 1)

    def test_deletion_must_preserve_active_binding(self):
        self.c.binding.side_effect = [21, 1, 0]
        with self.assertRaisesRegex(ValueError, "changed after failed deletion"):
            self.replay()


class RejectedFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.p = Player.__new__(Player)
        self.p.current = 1
        self.call = Mock()
        self.error = Mock(return_value=0x502)
        self.state = {0x8E24: 0, 0x8E23: 0, 0x8E25: 17, 0x8B8D: 0}
        functions = {"glIsTransformFeedback": lambda n: n in (17, 19), "glGetError": self.error}
        self.p.ctx = SimpleNamespace(
            context=1, check=Mock(), feedback_objects={2: 17, 3: 19}, deleted_feedback={1: 15},
            binding=self.state.__getitem__, fn=lambda name, *rest: functions.get(name, self.call),
        )

    def replay(self, op, *args, code=0x502, query=True):
        wire = struct.pack(f"<{len(args)}IQI", *args, 1, code)
        if query:
            wire += struct.pack("<IQI", 0x0200003C, 0, code)
        with patch("gles_play._read", return_value=([wire], {})):
            self.p.s = Stream("in-memory")
        self.p.gl(op)
        self.assertEqual(self.p.s.get("IQI"), (0x0200003C, 0, code))

    def test_failed_begin_pause_resume_end_follow_current_state(self):
        for op in (0xA9, 0xD0, 0xD5):
            self.replay(op)
        self.replay(0x8F, 4)
        self.state[0x8E24] = 1
        self.replay(0x8F, 0)
        self.replay(0xD5)
        with self.assertRaises(ValueError):
            self.replay(0xD0)
        with self.assertRaises(ValueError):
            self.replay(0xA9)
        self.state[0x8E23] = 1
        self.replay(0xD0)
        with self.assertRaises(ValueError):
            self.replay(0xD5)
        self.assertEqual(self.call.call_count, 7)

    def test_bind_uses_local_names_and_rejects_reuse(self):
        self.replay(0x93, 0x8E22, 1)
        self.call.assert_called_with(0x8E22, 15)
        self.replay(0x93, 0x8E22, 0xFFFFFFFF)
        self.call.assert_called_with(0x8E22, 0xFFFFFFFF)
        self.state[0x8E24] = 1
        self.replay(0x93, 0x8E22, 3)
        self.call.assert_called_with(0x8E22, 19)
        self.p.ctx.feedback_objects[4] = 15
        with self.assertRaises(ValueError):
            self.replay(0x93, 0x8E22, 1)
        self.assertEqual(self.call.call_count, 3)

    def test_invalid_mode_requires_both_error_records_and_real_driver_error(self):
        self.error.return_value = 0x500
        self.replay(0x8F, 0xFFFFFFFF, code=0x500)
        with self.assertRaises(ValueError):
            self.replay(0x8F, 0xFFFFFFFF, code=0x500, query=False)
        self.call.assert_called_once_with(0xFFFFFFFF)
        self.error.return_value = 0
        with self.assertRaisesRegex(ValueError, "error mismatch"):
            self.replay(0x8F, 0xFFFFFFFF, code=0x500)
