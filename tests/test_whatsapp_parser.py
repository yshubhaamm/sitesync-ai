from datetime import datetime

from app.services import whatsapp_parser


def test_parses_android_format_line():
    line = "12/08/24, 9:15 am - Ramesh Kumar: brickwork ho gya"
    msg = whatsapp_parser.parse_line(line)
    assert msg is not None
    assert msg.sender == "Ramesh Kumar"
    assert msg.text == "brickwork ho gya"
    assert msg.timestamp == datetime(2024, 8, 12, 9, 15)
    assert msg.is_system_message is False


def test_parses_ios_format_line():
    line = "[12/08/2024, 9:41:03 AM] Ramesh Kumar: cement kal ayega"
    msg = whatsapp_parser.parse_line(line)
    assert msg is not None
    assert msg.sender == "Ramesh Kumar"
    assert msg.text == "cement kal ayega"
    assert msg.timestamp is not None


def test_flags_system_messages():
    line = "12/08/24, 9:00 am - Messages and calls are end-to-end encrypted."
    msg = whatsapp_parser.parse_line(line)
    assert msg is not None
    assert msg.is_system_message is True
    assert msg.sender is None


def test_continuation_lines_are_merged():
    raw_text = (
        "12/08/24, 9:15 am - Ramesh Kumar: cement 50 bags chahiye\n"
        "urgent hai bhai\n"
        "12/08/24, 9:20 am - Suresh Contractor: ok bhej raha hu\n"
    )
    messages = whatsapp_parser.parse_export(raw_text)
    assert len(messages) == 2
    assert messages[0].sender == "Ramesh Kumar"
    assert messages[0].text == "cement 50 bags chahiye\nurgent hai bhai"
    assert messages[0].is_continuation is True
    assert messages[1].sender == "Suresh Contractor"


def test_parse_export_skips_blank_lines_and_leading_noise():
    raw_text = (
        "\n"
        "some export header junk with no timestamp\n"
        "12/08/24, 9:15 am - Ramesh Kumar: brickwork ho gya\n"
        "\n"
    )
    messages = whatsapp_parser.parse_export(raw_text)
    assert len(messages) == 1
    assert messages[0].text == "brickwork ho gya"


# --- real-world export quirks ------------------------------------------------------------------
def test_invisible_marks_do_not_break_line_or_text_recognition():
    raw = ("\u200e[12/08/2024, 9:41:03 AM] Ramesh: slab ka kaam complete\n"
           "12/08/24, 9:50 am - Ramesh: \u200e<Media omitted>\n")
    msgs = whatsapp_parser.parse_export(raw)
    assert [m.text for m in msgs] == ["slab ka kaam complete", "<Media omitted>"]
    assert msgs[0].timestamp == datetime(2024, 8, 12, 9, 41, 3)


def test_narrow_nbsp_and_unspaced_am_pm_are_parsed():
    msgs = whatsapp_parser.parse_export("12/08/24, 9:15\u202fam - A: x\n12/08/24, 9:16pm - A: y\n")
    assert [m.timestamp.hour for m in msgs] == [9, 21]


def test_date_order_detection():
    assert whatsapp_parser.detect_date_order("25/08/24, 9:15 am - A: x") == ("dmy", False)
    assert whatsapp_parser.detect_date_order("08/25/24, 9:15 AM - A: x") == ("mdy", False)
    assert whatsapp_parser.detect_date_order("08/12/24, 9:15 AM - A: x") == ("dmy", True)     # cannot know -> flagged
    assert whatsapp_parser.parse_export("08/25/24, 9:15 AM - A: x")[0].timestamp == datetime(2024, 8, 25, 9, 15)
