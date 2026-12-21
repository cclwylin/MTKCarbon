"""Check transform feedback error packets, including the application glGetError."""

import struct
import unittest

from gles_coverage import cross_environment
from gles_record import PTR, encode, shader_error_packet


BAD = 0xFFFFFFFF


class FeedbackRecordTests(unittest.TestCase):
    def check_packet(self, op, a, b, c, error, args):
        header = struct.pack("<I", 0x02000000 | op)
        tail = struct.pack("<QIIQI", 1, error, 0x0200003C, 0, error)
        self.assertEqual(shader_error_packet(op, a, b, c, error), header + args + tail)

    def test_name_lists_preserve_only_defined_inputs(self):
        self.check_packet(0xAF, BAD, 1, 0, 0x501, struct.pack("<IQ", BAD, PTR))
        self.check_packet(0xA2, BAD, 0, 0, 0x501, struct.pack("<IQ", BAD, 0))
        self.check_packet(0xA2, 2, 2, 3, 0x502, struct.pack("<IQQII", 2, PTR, 2, 2, 3))

    def test_binding_target_and_begin_mode_select_error(self):
        for target, obj, error in ((BAD, 1, 0x500), (0x8E22, 2, 0x502),
                                   (0x8E22, 1, 0x502), (0x8E22, BAD, 0x502)):
            self.check_packet(0x93, target, obj, 0, error, struct.pack("<II", target, obj))
        for mode, error in ((BAD, 0x500), (0, 0x502), (4, 0x502)):
            self.check_packet(0x8F, mode, 0, 0, error, struct.pack("<I", mode))

    def test_end_pause_and_resume_have_no_arguments(self):
        for op in (0xA9, 0xD0, 0xD5):
            self.check_packet(op, 0, 0, 0, 0x502, b"")

    def test_rejected_getter_has_four_pointer_tokens_and_no_output(self):
        for program, index in ((7, 0), (1, 1), (4, 0)):
            args = struct.pack("<III4Q", program, index, 32, PTR, PTR, PTR, PTR)
            self.check_packet(0xC2, program, index, 32, 0x501, args)

    def test_varying_array_has_one_padded_string_or_a_null_pointer(self):
        for program, mode, error in ((5, 0x8C8C, 0x501), (1, 0x8C8C, 0x502), (2, 0, 0x500)):
            args = struct.pack("<II4Q", program, 1, PTR, 1, PTR, 11)
            args += b"gl_Position\0" + struct.pack("<I", mode)
            self.check_packet(0xDE, program, 1, mode, error, args)
        for count, mode in ((BAD, 0x8C8C), (5, 0x8C8D), (0x7FFFFFFF, 0x8C8D)):
            self.check_packet(0xDE, 2, count, mode, 0x501, struct.pack("<IIQI", 2, count, 0, mode))

    def test_invalid_event_shapes_and_error_codes_are_rejected(self):
        for row in (
            (0xAF, BAD, 0, 0, 0x501), (0xA2, BAD, 1, 0, 0x501), (0xA2, 2, 2, 3, 0x501),
            (0xA2, 2, 2, 2, 0x502), (0xA2, 2, 0, 3, 0x502),
            (0x93, BAD, 1, 0, 0x502), (0x93, 0x8E22, 1, 0, 0x500),
            (0x8F, BAD, 0, 0, 0x502), (0x8F, 4, 0, 0, 0x500),
            (0xA9, 1, 0, 0, 0x502), (0xD0, 0, 0, 0, 0x501), (0xD5, 0, 0, 1, 0x502),
            (0xC2, 7, 0, 31, 0x501), (0xC2, 1, 1, 32, 0x502), (0xC2, 1, 2, 32, 0x501),
            (0xDE, 2, 4, 0x8C8D, 0x501), (0xDE, 2, 5, 0x8C8C, 0x501),
            (0xDE, 2, 0x80000000, 0x8C8D, 0x501), (0xDE, 2, BAD, 0x8C8D, 0x501),
            (0xDE, 2, 1, 0, 0x502), (0xDE, 2, BAD, 0x8C8C, 0x500),
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                shader_error_packet(*row)

    def test_immediate_application_error_required_and_no_frame_invented(self):
        event = struct.pack("<5I", 0x112, 0xAF, BAD, 1, 0)
        query = struct.pack("<II", 0x10A, 0x501)
        for raw in (event, event + bytes(4) + query, event + query[:-1]):
            with self.assertRaises(ValueError):
                encode(raw, 1, shader_probe=True)
        with self.assertRaises(ValueError):
            encode(event + query, 1)
        with self.assertRaisesRegex(ValueError, "expected 1 full GLES frames, observed 0"):
            encode(event + query, 1, shader_probe=True)

    def test_feedback_probes_are_scoped_to_nine_negative_cases(self):
        prefix = "dEQP-GLES31.functional.debug.negative_coverage."
        for mode in ("callbacks", "log", "get_error"):
            for case in (
                "gen_transform_feedbacks", "delete_transform_feedbacks", "bind_transform_feedback",
                "begin_transform_feedback", "end_transform_feedback", "pause_transform_feedback",
                "resume_transform_feedback", "get_transform_feedback_varying", "transform_feedback_varyings",
            ):
                name = prefix + mode + ".shader." + case
                env = cross_environment(name)
                self.assertEqual(env["MTK_GLES_FEEDBACK_PROBE"], "1")
                self.assertEqual(env["MTK_GLES_SHADER_PROBE"], "1")
                self.assertNotIn("MTK_GLES_FEEDBACK_PROBE", cross_environment(name + "_extra"))
        for other in ("callbacks.buffer.gen_transform_feedbacks", "invalid.shader.bind_transform_feedback",
                      "callbacks.shader.create_shader"):
            self.assertNotIn("MTK_GLES_FEEDBACK_PROBE", cross_environment(prefix + other))
