from aria_voice.text import speakable, split_first_chunk


def test_speakable():
    assert speakable("Hello.")
    assert speakable("1.")
    for s in ("—", "…", "*", "•", "🙂", "​", "-", ""):
        assert not speakable(s)


def test_split_first_chunk():
    text = "Doctor Haridas operates at two hospitals in Kochi, and you can book online any day of the week."
    first, rest = split_first_chunk(text, 8)
    assert first.endswith(",") and rest.startswith("and")
    assert split_first_chunk("Short one.", 8) == ("Short one.", "")
