"""Unit tests for ADKD0DataBlock: the navigation data stream tracks word updates."""

from bitstring import BitArray

import osnma.receiver.receiver                                         # noqa: F401  (must be the first osnma import)
from osnma.cryptographic.gst_class import GST
from osnma.osnma_core.nav_data_manager import ADKD0DataBlock
from osnma.structures.adkd import adkd_masks
from tests.unit.helpers import authenticated, run_receiver, test_vector_rows

WORD_BITS = {word_type: info['bits'][1] - info['bits'][0] for word_type, info in adkd_masks[0]['adkd'].items()}
IOD = BitArray(uint=77, length=10)


def word(word_type: int, filler: int) -> BitArray:
    """The authenticated part of a word: the IOD first for WT1-4, then a recognizable filler."""
    length = WORD_BITS[word_type]
    if word_type == 5:
        return BitArray(uint=filler, length=length)
    return IOD + BitArray(uint=filler, length=length - 10)


def stream_of(block: ADKD0DataBlock) -> BitArray:
    stream = BitArray()
    for word_type in (1, 2, 3, 4, 5):
        stream.append(block.words[word_type])
    return stream


def complete_block() -> ADKD0DataBlock:
    block = ADKD0DataBlock(GST(wn=1248, tow=345601))
    for position, word_type in enumerate((2, 4, 1, 3, 5)):
        block.add_word(word_type, word(word_type, word_type), GST(wn=1248, tow=345601 + 2 * position))
    return block


def test_stream_is_built_when_the_fifth_word_arrives():
    block = ADKD0DataBlock(GST(wn=1248, tow=345601))
    for position, word_type in enumerate((2, 4, 1, 3)):
        block.add_word(word_type, word(word_type, word_type), GST(wn=1248, tow=345601 + 2 * position))
        assert block.nav_data_stream is None and not block.gst_completed
    block.add_word(5, word(5, 5), GST(wn=1248, tow=345609))
    assert block.nav_data_stream == stream_of(block)
    assert len(block.nav_data_stream) == adkd_masks[0]['len']
    assert block.gst_completed == GST(wn=1248, tow=345609)


def test_replacing_a_word_changes_the_stream():
    block = complete_block()
    before = BitArray(block.nav_data_stream)
    for word_type in (1, 2, 3, 4, 5):
        changed_at = GST(wn=1248, tow=345631 + word_type)
        block.add_word(word_type, word(word_type, 1000 + word_type), changed_at)
        assert block.nav_data_stream == stream_of(block), f'the stream does not hold the new WT{word_type}'
        assert block.nav_data_stream != before
        # The data is as old as its last change: this is the time the TS test compares with the key
        assert block.gst_completed == changed_at
        before = BitArray(block.nav_data_stream)


def test_repeating_a_word_changes_nothing():
    block = complete_block()
    stream, completed = BitArray(block.nav_data_stream), block.gst_completed
    for word_type in (1, 2, 3, 4, 5):
        block.add_word(word_type, word(word_type, word_type), GST(wn=1248, tow=345661 + word_type))
    assert block.nav_data_stream == stream
    assert block.gst_completed == completed, 'a repeated word does not make the data newer'
    assert block.last_gst_updated == GST(wn=1248, tow=345666)


def test_authenticated_stream_is_the_stream_of_the_words(tmp_path):
    """In a receiver run, every ADKD0 block that authenticated data holds the stream of its current words."""
    receiver = run_receiver(test_vector_rows(6), tmp_path)
    assert len(authenticated(receiver, 0)) >= 4
    blocks = 0
    for manager in receiver.receiver_state.nav_data_structure.adkd0_data_managers.values():
        for block in manager.adkd0_data_blocks:
            if block.gst_completed:
                blocks += 1
                assert block.nav_data_stream == stream_of(block)
    assert blocks >= 4
