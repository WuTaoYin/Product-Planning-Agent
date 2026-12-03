"""Video caption fallback is explicit, source bounded, and never a relevance gate."""
import pytest

from mvp.pipeline.video_policy import apply_video_content_policy as apply_policy


@pytest.mark.parametrize('platform,field', [
    ('bilibili', 'desc'), ('bilibili', 'description'), ('bilibili', 'title'), ('douyin', 'desc'),
    ('douyin', 'title'), ('xiaohongshu', 'desc'), ('xiaohongshu', 'text'),
    ('xiaohongshu', 'content'), ('xiaohongshu', 'title'),
])
def test_known_published_caption_fields_have_explicit_basis(platform, field):
    item = {'id': 'sample-id', 'is_video': True, field: '  文创用品使用说明  ',
            'url': 'https://example.invalid/video/sample-id',
            'native_summary_status': 'not_provided', 'summary': '', 'summary_origin': 'unavailable',
            'relevance': 'pending_ai_screening'}
    result = apply_policy(item, platform, 'caption')
    assert result['summary'] == '文创用品使用说明'
    assert result['summary_origin'] == 'video_caption'
    assert result['content_basis'] == 'video_caption_text_only'
    assert result['video_caption_source_field'] == field
    assert result['video_caption_source_url'] == item['url']
    assert '画面' in result['video_content_disclaimer']
    assert result['video_caption_scope'] == ('title_only' if field == 'title' else 'published_caption')
    assert result['native_summary_status'] == 'not_provided'
    assert result['relevance'] == 'pending_ai_screening'
    assert item['summary'] == ''


@pytest.mark.parametrize('platform,origin', [
    ('bilibili', 'bilibili_native_ai_summary'), ('douyin', 'douyin_native_ai_summary'),
    ('douyin', 'douyin_native_ai_chapters'), ('xiaohongshu', 'xiaohongshu_native_ai_summary'),
])
def test_caption_policy_uses_published_text_instead_of_native_summary(platform, origin):
    item = {'is_video': True, 'summary': ' 官方总结原文\n ', 'summary_origin': origin,
            'content_basis': 'platform_native_summary_basis_unverified',
            'native_summary_status': 'available', 'desc': '发布文案', 'title': '视频文案'}
    result = apply_policy(item, platform, 'caption')
    assert result['summary'] == '发布文案'
    assert result['summary_origin'] == 'video_caption'
    assert result['unused_summary_evidence']['summary'] == item['summary']
    assert item['summary_origin'] == origin
    assert apply_policy(item, platform, 'native_only') == item


@pytest.mark.parametrize('policy', ['native_only', 'transcript', 'manual_summary', '', None])
def test_only_controlled_caption_argument_enables_fallback(policy):
    item = {'is_video': True, 'title': '公开视频文案', 'video_fallback': 'caption',
            'raw': {'video_fallback': 'caption', 'desc': '嵌套内容'},
            'summary': '', 'summary_origin': 'unavailable'}
    assert apply_policy(item, 'douyin', policy) == item


def test_missing_or_whitespace_caption_does_not_use_comments_or_page_text():
    item = {'is_video': True, 'desc': '  ', 'description': None, 'title': ' ',
            'comments': [{'content': '用户评论'}], 'comment_text': '用户评论',
            'pageText': '页面通用内容', 'raw': {'desc': '嵌套未知来源'},
            'summary': '', 'summary_origin': 'unavailable', 'native_summary_status': 'request_failed'}
    result = apply_policy(item, 'bilibili', 'caption')
    assert result['summary'] == '' and result['relevance'] == 'pending_content'
    assert result['summary_origin'] == 'unavailable'


@pytest.mark.parametrize('classification', [{}, {'type': 'normal'}, {'is_video': False, 'type': 'video'}])
def test_xhs_image_or_unknown_type_does_not_become_video_caption(classification):
    item = {**classification, 'desc': '图文笔记正文'}
    assert apply_policy(item, 'xiaohongshu', 'caption') == item


@pytest.mark.parametrize('classification', [{'type': 'video'}, {'note_type': 'video'}, {'is_video': True}])
def test_xhs_confirmed_video_can_use_published_caption(classification):
    result = apply_policy({**classification, 'desc': '视频发布文案'}, 'xiaohongshu', 'caption')
    assert result['summary_origin'] == 'video_caption'


def test_caption_fields_have_deterministic_source_priority():
    result = apply_policy({'desc': '完整简介', 'description': '其他简介'}, 'bilibili', 'caption')
    assert result['summary'] == '完整简介' and result['video_caption_source_field'] == 'desc'


@pytest.mark.parametrize('platform', ['bilibili', 'douyin', 'xiaohongshu'])
def test_title_is_explicitly_the_weakest_caption_without_claiming_details(platform):
    result = apply_policy({'is_video': True, 'desc': '', 'title': '原来有这么多好玩的文物文创！'}, platform, 'caption')
    assert result['summary_origin'] == 'video_caption'
    assert result['video_caption_source_field'] == 'title'
    assert result['video_caption_scope'] == 'title_only'
    assert '弱相关性' in result['video_content_disclaimer']
    assert '不能据此推断视频细节' in result['video_content_disclaimer']


def test_empty_native_summary_can_use_caption_but_retains_native_status():
    result = apply_policy({'summary': ' ', 'summary_origin': 'douyin_native_ai_summary',
                           'native_summary_status': 'not_provided', 'title': '真实发布文案'}, 'douyin', 'caption')
    assert result['summary_origin'] == 'video_caption'
    assert result['native_summary_status'] == 'not_provided'


def test_unrelated_platform_and_explicit_nonvideo_are_unchanged():
    item = {'desc': '商品详情', 'is_video': False}
    assert apply_policy(item, 'douyin', 'caption') == item
    assert apply_policy(item, 'taobao', 'caption') == item


def test_bad_input_is_rejected_without_io():
    with pytest.raises(TypeError):
        apply_policy([], 'douyin', 'caption')


def test_caption_missing_never_uses_native_summary_or_stale_caption_fields():
    item = {'is_video': True, 'title': ' ', 'summary': '官方总结内容',
            'summary_origin': 'douyin_native_ai_summary',
            'content_basis': 'platform_native_summary_basis_unverified',
            'video_caption_source_field': 'desc', 'video_caption_scope': 'published_caption',
            'relevance': 'relevant', 'relevance_model': 'upstream-claim'}
    result = apply_policy(item, 'douyin', 'caption')
    assert result['summary'] == '' and result['summary_origin'] == 'unavailable'
    assert result['relevance'] == 'pending_content'
    assert 'video_caption_source_field' not in result
    assert result['unused_summary_evidence']['summary'] == '官方总结内容'
