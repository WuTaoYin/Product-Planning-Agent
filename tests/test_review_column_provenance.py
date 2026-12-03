"""Review URLs are provenance, never the text used for topic classification."""
import pandas as pd
import pytest

from mvp.services import column_mapper


@pytest.mark.parametrize('link_column', ['评论链接', '评价链接', 'review_url', 'comment_link'])
def test_link_before_review_body_does_not_occupy_text_slot(link_column):
    original = pd.DataFrame({link_column: ['https://example.invalid/review/1', None],
                             '评价内容': ['包装破损', '出差带着很方便']})
    normalized, mapping = column_mapper.normalize_columns(original, 'reviews')
    assert mapping[link_column] is None
    assert mapping['评价内容'] == 'review_text'
    assert normalized['review_text'].tolist() == original['评价内容'].tolist()
    assert normalized[link_column].tolist() == original[link_column].tolist()
    assert original.columns.tolist() == [link_column, '评价内容']
    renormalized, _ = column_mapper.normalize_columns(normalized, 'reviews')
    pd.testing.assert_frame_equal(normalized, renormalized)


def test_link_only_file_cannot_pass_review_body_requirement():
    frame = pd.DataFrame({'评论链接': ['https://example.invalid/review/1']})
    assert column_mapper.missing_required(frame, 'reviews') == ['评价内容']
