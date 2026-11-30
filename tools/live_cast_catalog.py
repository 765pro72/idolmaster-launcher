"""Build the offline MV wardrobe from installed master and ADV references."""

import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile

from local_playability import allow_live, open_table, read_rows, text_field

OUTPUT = Path('mitm/live-cast-catalog.json')
ASSET = re.compile(rb'(?<![a-z0-9_])(mdl_chr_([a-z0-9]{4})-[a-z0-9-]+_(body|face|hair))(?![a-z0-9_])')
PART = re.compile(r'mdl_chr_[a-z0-9-]+_(?:body|face|hair)')
ID = re.compile(r'[a-z0-9-]+')
NON_IDOL = {'trvo', 'trda', 'trvi', 'jkno', 'ktko'}


def string(fields, tag):
    return (text_field(fields, tag) or b'').decode('utf-8')


def live_allowed(fields, wire):
    for tag, kind, _, number, data in fields:
        if tag != 13:
            continue
        if kind == 0 and number == 3:
            return False
        if kind == 2:
            offset = 0
            while offset < len(data):
                value, offset = wire._rv(data, offset)
                if value == 3:
                    return False
    return True


def story_assets(resources, candidates):
    """Accept only asset triples present together in a local ADV script."""
    result = {}
    for file in sorted(resources.glob('adv_*.txt')):
        by_character = defaultdict(lambda: defaultdict(set))
        for match in ASSET.finditer(file.read_bytes()):
            asset, actor, part = (item.decode('ascii') for item in match.groups())
            if actor in candidates:
                by_character[actor][part].add(asset)
        for actor, parts in by_character.items():
            if actor not in result and all(len(parts[part]) == 1 for part in ('body', 'face', 'hair')):
                result[actor] = {part: next(iter(parts[part])) for part in ('body', 'face', 'hair')}
    return result


def body_asset(ident):
    return f'mdl_chr_{ident}_body' if ID.fullmatch(ident) else ''


def catalog(tables, resources, wire):
    heads = {key.decode('ascii'): wire.fields(blob) for key, blob in tables['CostumeHead'].items()}
    own = defaultdict(list)
    motif_owners = defaultdict(set)
    for key, blob in tables['Costume'].items():
        fields = wire.fields(allow_live(blob, wire))
        ident, owner, motif = (string(fields, tag) for tag in (1, 2, 4))
        body = body_asset(ident)
        if ident.encode() != key or not (body and owner):
            continue
        if motif:
            motif_owners[motif].add(owner)
        if live_allowed(fields, wire):
            name = string(fields, 3) or ident
            order = next((value for tag, kind, _, value, _ in fields if (tag, kind) == (99, 0)), 0)
            own[owner].append(dict(id=ident, name=name, body=body, motif=motif, owner=owner, order=order))

    characters = {}
    for ident, blob in tables['Character'].items():
        fields = wire.fields(blob)
        actor = string(fields, 1)
        if actor.encode() != ident or actor in NON_IDOL:
            continue
        playable = any((tag, kind, value) == (6, 0, 1) for tag, kind, _, value, _ in fields)
        name = string(fields, 2) + string(fields, 3)
        head = heads.get(string(fields, 22)) or heads.get(string(fields, 20)) or []
        face, hair = string(head, 5), string(head, 4)
        default = body_asset(string(fields, 25) or string(fields, 23))
        if name:
            characters[actor] = dict(id=actor, name=name, story=not playable, body=default, face=face, hair=hair)

    for actor, assets in story_assets(resources, {key for key, row in characters.items() if row['story']}).items():
        if not all(PART.fullmatch(characters[actor][part]) for part in assets):
            characters[actor].update(assets)

    cast = [actor for actor in characters.values()
            if all(PART.fullmatch(actor[part]) for part in ('body', 'face', 'hair'))]
    cast_by_id = {actor['id']: actor for actor in cast}
    hairstyles = {}
    for ident, head in sorted(heads.items()):
        owner, name, hair, face = (string(head, tag) for tag in (2, 3, 4, 5))
        actor = cast_by_id.get(owner)
        if (actor and face == actor['face'] and PART.fullmatch(hair)
                and hair.startswith(f'mdl_chr_{owner}-') and hair.endswith('_hair')
                and hair != actor['hair']):
            hairstyles.setdefault((owner, hair), dict(name=name or ident, owner=owner, hair=hair))
    costumes = []
    for actor in cast:
        for costume in own[actor['id']]:
            costume['exclusive'] = bool(costume['motif']) and motif_owners[costume['motif']] == {actor['id']}
            head = heads.get(f"costume_head_{costume['id']}", ())
            hair = string(head, 4)
            if (actor['id'], hair) in hairstyles:
                costume['hair'] = hair
            costumes.append(costume)
    return {
        'format': 1,
        'actors': sorted(cast, key=lambda actor: (actor['story'], actor['id'])),
        'costumes': sorted(costumes, key=lambda costume: (costume['owner'], costume['order'], costume['id'])),
        'hairstyles': list(hairstyles.values()),
        'unverified_story': [actor for actor in characters.values() if actor['story'] and actor not in cast],
    }


def prepare(game, cache, master, reader, lifecycle, wire):
    packs = {pack['type']: pack for pack in master['packs']}
    tables = {}
    for name in ('Character', 'Costume', 'CostumeHead'):
        pack = packs[name]
        source = cache / lifecycle.cache_name(pack)
        reader.validate(source, pack['key'], name, pack['size'])
        with open_table(reader, source, pack) as (db, check):
            tables[name] = read_rows(reader, db, check, name)
    result = catalog(tables, game / 'gakumas-local/local-files/resource', wire)
    result['master_sha256'] = master['response_sha256']
    if not result['actors'] or not result['costumes']:
        raise ValueError('No complete character and costume models in the installed master')
    return result


def main(root, game):
    sys.path.insert(0, str(root / 'mitm'))
    import master_lifecycle as lifecycle
    import unlock as wire
    from master_integrity import IntegrityReader

    cache = Path(os.environ['LOCALAPPDATA']).parent / 'LocalLow/BANDAI NAMCO Entertainment Inc_/gakumas/EB0A191797624DD3A48FA681D3061212'
    with IntegrityReader(game) as reader:
        result = prepare(game, cache, lifecycle.current(root, wire), reader, lifecycle, wire)
    path = root / OUTPUT
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        stream.write(lifecycle.json_bytes(result))
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)
    print(json.dumps({key: len(result[key]) for key in ('actors', 'costumes', 'unverified_story')}))


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
