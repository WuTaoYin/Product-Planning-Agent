"""Inline shared presentation assets without changing business scripts or server routes."""
from pathlib import Path
from urllib.parse import quote
import argparse
import re

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / 'src' / 'mvp' / 'static'


def source(name):
    return (STATIC / name).read_text(encoding='utf-8').strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--research-only', action='store_true', help='Only synchronize the research workbench.')
    args = parser.parse_args()
    pages = [('research.html', 'research')] if args.research_only else [('index.html', 'analysis'), ('research.html', 'research'), ('douyin_comments.html', 'comments')]
    favicon_uri = 'data:image/svg+xml,' + quote(source('favicon.svg'), safe='')
    for name, surface in pages:
        path = STATIC / name
        html = path.read_text(encoding='utf-8')
        business_pattern = r'<script\b(?![^>]*\bdata-workbench-ui=)[^>]*>[\s\S]*?</script>'
        business_scripts = re.findall(business_pattern, html)
        html = re.sub(r'\n*<!-- WORKBENCH_UI_(HEAD|BODY)_START -->[\s\S]*?<!-- WORKBENCH_UI_\1_END -->\n*', '', html)
        for tag in ['html', 'body']:
            html = re.sub(r'<' + tag + r'\b([^>]*)>', lambda m: '<' + tag + re.sub(r'\sdata-ui-surface="[^"]*"', '', m[1]) + ' data-ui-surface="' + surface + '">', html, count=1)
        styles = source('ui-theme.css')
        if surface == 'research':
            styles += ('\n' + source('ui-research.css') + '\n' + source('ui-journey.css')
                       + '\n' + source('ui-collection-routes.css') + '\n' + source('ui-survey.css')
                       + '\n' + source('ui-chat.css') + '\n' + source('ui-light.css')
                       + '\n' + source('ui-restraint.css') + '\n' + source('ui-type-scale.css')
                       + '\n' + source('ui-workbench.css') + '\n' + source('ui-workbench-decision.css')
                       + '\n' + source('ui-workbench-pain.css') + '\n' + source('ui-workbench-commerce.css'))
        else:
            if surface == 'comments':
                styles += '\n' + source('ui-comments.css')
            styles += '\n' + source('ui-light.css')
        head = '\n<!-- WORKBENCH_UI_HEAD_START -->\n<link rel="icon" type="image/svg+xml" href="' + favicon_uri + '">\n<meta name="color-scheme" content="light dark">\n<style data-workbench-ui="theme">\n' + styles + '\n</style>\n<script data-workbench-ui="core">\n' + source('ui-core.js') + '\n</script>\n<!-- WORKBENCH_UI_HEAD_END -->\n'
        body = '\n<!-- WORKBENCH_UI_BODY_START -->\n<script data-workbench-ui="liquid-nav">\n' + source('ui-liquid-nav.js') + '\n</script>\n<script data-workbench-ui="grid">\n' + source('ui-grid.js') + '\n</script>\n'
        if surface == 'research':
            body += '<script data-workbench-ui="workbench-commerce">\n' + source('ui-workbench-commerce.js') + '\n</script>\n'
            body += '<script data-workbench-ui="workbench-collection">\n' + source('ui-workbench-collection.js') + '\n</script>\n'
            body += '<script data-workbench-ui="workbench-decision">\n' + source('ui-workbench-decision.js') + '\n</script>\n'
            body += '<script data-workbench-ui="journey">\n' + source('ui-journey.js') + '\n</script>\n'
            body += '<script data-workbench-ui="collection-routes">\n' + source('ui-collection-routes.js') + '\n</script>\n'
            body += '<script data-workbench-ui="survey">\n' + source('ui-survey.js') + '\n</script>\n'
            body += '<script data-workbench-ui="chat">\n' + source('ui-chat.js') + '\n</script>\n'
        body += '<!-- WORKBENCH_UI_BODY_END -->\n'
        assert html.count('</head>') == 1 and html.count('</body>') == 1
        # Inline JS may contain closing HTML tags inside srcdoc strings.
        # Insert at the document boundaries, never inside those string literals.
        html = (head + '</head>').join(html.rsplit('</head>', 1))
        html = (body + '</body>').join(html.rsplit('</body>', 1))
        assert re.findall(business_pattern, html) == business_scripts, 'Business script changed during UI synchronization'
        path.write_text(html, encoding='utf-8', newline='\n')
        print(f'Synced shared UI into {name}; business scripts preserved.')


if __name__ == '__main__':
    main()
