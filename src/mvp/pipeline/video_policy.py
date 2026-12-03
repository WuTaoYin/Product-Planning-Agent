"""Pure source-labelled video text policy; acquisition and AI screening live elsewhere.

Callers pass a controlled top-level policy. Row-local settings and nested raw
records never enable fallback. Caption text is published metadata, not a claim
that a model watched the video.
"""
from __future__ import annotations


_NATIVE_ORIGINS = {
    'bilibili': {'bilibili_native_ai_summary'},
    'douyin': {'douyin_native_ai_summary', 'douyin_native_ai_chapters'},
    'xiaohongshu': {'xiaohongshu_native_ai_summary', 'xiaohongshu_native_ai_chapters'},
}
_CAPTION_FIELDS = {
    'bilibili': ('desc', 'description', 'title'),
    'douyin': ('desc', 'title'),
    'xiaohongshu': ('desc', 'text', 'content', 'title'),
}
_CAPTION_DISCLAIMER = '仅依据视频发布文案；未读取画面或音轨，不能据此确认视频演示细节。'
_TITLE_DISCLAIMER = '仅依据公开视频标题进行弱相关性初筛；未读取完整文案、画面或音轨，不能据此推断视频细节。'


def apply_video_content_policy(item: dict, platform: str, fallback: str = 'native_only') -> dict:
    """Return a copy; caption uses publication text only, other policies stay intact.

    Only known upstream publication fields on the supplied record are eligible.
    The collector remains responsible for authenticating their source and for
    running fresh DeepSeek relevance screening before requesting comments.
    This helper grants neither relevance nor permission to collect comments.
    """
    if not isinstance(item, dict):
        raise TypeError('video metadata must be a dictionary')
    result = dict(item)
    if platform not in _CAPTION_FIELDS or item.get('is_video') is False:
        return result
    if platform == 'xiaohongshu' and not (item.get('is_video') is True
            or item.get('type') == 'video' or item.get('note_type') == 'video'):
        return result
    if fallback != 'caption':
        return result
    # Keep previously supplied summaries as source evidence, never as the basis
    # of the caption policy. In particular, missing captions cannot silently
    # fall back to an official summary or a transcript.
    summary = item.get('summary')
    if (isinstance(summary, str) and summary.strip()
            and item.get('summary_origin') != 'video_caption'):
        result['unused_summary_evidence'] = {
            'summary': summary, 'summary_origin': item.get('summary_origin'),
            'content_basis': item.get('content_basis')}
    result.update(summary='', summary_origin='unavailable', content_basis='metadata_only',
                  relevance='pending_content', published_content_policy='caption_only')
    for field in ('video_caption_source_field', 'video_caption_source_url',
                  'video_caption_scope', 'video_content_disclaimer'):
        result.pop(field, None)
    for field in _CAPTION_FIELDS[platform]:
        text = item.get(field)
        if not isinstance(text, str) or not text.strip():
            continue
        source_url = next((item[key] for key in ('source_url', 'url', 'href')
                           if isinstance(item.get(key), str) and item[key].strip()), '')
        result.update(summary=text.strip(), summary_origin='video_caption',
                      content_basis='video_caption_text_only',
                      relevance='pending_ai_screening',
                      video_caption_source_field=field, video_caption_source_url=source_url,
                      video_caption_scope='title_only' if field == 'title' else 'published_caption',
                      video_content_disclaimer=_TITLE_DISCLAIMER if field == 'title' else _CAPTION_DISCLAIMER)
        return result
    return result
