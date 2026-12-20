import argparse
import json
from pathlib import Path
import re
import shutil
import zipfile

ROOT = Path(__file__).resolve().parent.parent
EXTENSION = ROOT / 'browser-extension'
PARTS = (
    'web/media/chroma-key.js',
    'web/media/preview-session.js',
    'web/media/web-avatar.js',
    'web/agent-avatar/conversations.js',
    'browser-extension/avatar-layout.js',
    'browser-extension/widget.js',
    'browser-extension/bootstrap.js',
)
ASSETS = (
    'background.js',
    'avatar-layout.js',
    'welcome.html',
    'management.html',
    'management.css',
    'management.js',
    'voices.js',
    'voices/serena.m4a',
    'voices/vivian.m4a',
    'voices/uncle-fu.m4a',
    '_locales/zh_CN/messages.json',
    'icons/avatar-16.png',
    'icons/avatar-32.png',
    'icons/avatar-48.png',
    'icons/avatar-128.png',
)


def main():
    cli = argparse.ArgumentParser(description='Build the Chromium Agent avatar extension.')
    cli.add_argument('output', type=Path)
    cli.add_argument('--store', action='store_true', help='Build a store upload with the manifest at the ZIP root.')
    args = cli.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    parts = []
    for path in PARTS:
        module = (ROOT / path).read_text(encoding='utf-8')
        parts.append(re.sub(r'^(?:import .+;\n|export )', '', module, flags=re.M))
    (output / 'content.js').write_text("(() => {\n'use strict';\n" + '\n'.join(parts) + '\n})();\n', encoding='utf-8')
    manifest = json.loads((EXTENSION / 'manifest.json').read_text(encoding='utf-8'))
    if args.store:
        manifest.pop('key', None)
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    for name in ASSETS:
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(EXTENSION / name, target)
    shutil.copy2(ROOT / 'web/agent-avatar/extension.css', output / 'extension.css')
    archive = output.parent / ('AgentAvatarExtension-store.zip' if args.store else 'AgentAvatarExtension.zip')
    prefix = '' if args.store else 'AgentAvatarExtension/'
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as package:
        for name in ('manifest.json', 'content.js', 'extension.css', *ASSETS):
            package.write(output / name, prefix + name)
    print(archive)


if __name__ == '__main__':
    main()
