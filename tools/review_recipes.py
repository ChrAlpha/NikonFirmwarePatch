#!/usr/bin/env python3
"""Generate maintainer candidate recipes; independently validate before release."""
import argparse
import hashlib
import itertools
import re
import json
from pathlib import Path
import sys
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from z8prores.package import Package,require_official_input
from features import FEATURES,compose

def format_catalog(catalog):
    # Keep range records readable and wrap profile index lists in groups of 16.
    def wrap(match):
        numbers = re.findall(r'\d+',match[1])
        return '"patches": [\n'+',\n'.join('        '+', '.join(numbers[i:i+16])
                                          for i in range(0,len(numbers),16))+'\n      ]'
    return re.sub(r'"patches": \[([\s\d,]+)\]', wrap, json.dumps(catalog,indent=2))+'\n'


def catalogue(profiles,known=()):
    """Replace each profile's rows by indices into known followed by the returned new unique rows."""
    rows=[];lookup={json.dumps(row,sort_keys=True):i for i,row in enumerate(known)}
    first=len(known)
    for profile in profiles.values():
        ids=[]
        for row in profile['patches']:
            key=json.dumps(row,sort_keys=True)
            if key not in lookup:lookup[key]=first+len(rows);rows.append(row)
            ids.append(lookup[key])
        profile['patches']=ids
    return rows


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--stock',type=Path,required=True)
    ap.add_argument('--output',type=Path,required=True,help='New directory for combinations.json and combinations-photo-lut.json')
    a=ap.parse_args()
    raw=a.stock.read_bytes();require_official_input(raw);package=Package(raw)
    a.output.mkdir(parents=True,exist_ok=False)
    # The four upstream groups keep their catalogue; photo-lut selections go to an overlay that
    # continues it, so combinations.json stays exactly what it is without photo-lut.
    profiles,lut={},{}
    for bits in itertools.product((False,True),repeat=len(FEATURES)):
        names=[f for f,on in zip(FEATURES,bits) if on]
        if not names:continue
        _,detail,rows=compose(package.eg,names,check_recipe=False)
        key='+'.join(names)
        photo_lut='photo-lut' in names
        (lut if photo_lut else profiles)[key]=dict(id='z8-c311-v050-'+''.join('1' if b else '0' for b in bits[:len(bits) if photo_lut else 4]),
                                                    features=names,patches=rows)
        print(key,len(rows),flush=True)
    # Bytes, not text: the overlay names the base file's digest on every host.
    rows=catalogue(profiles)
    base=format_catalog(dict(schema=2,scope='Pinned feature-byte recipes; independent validation and camera coverage are documented separately.',profiles=profiles,patches=rows)).encode()
    (a.output/'combinations.json').open('xb').write(base)
    overlay=catalogue(lut,rows)
    (a.output/'combinations-photo-lut.json').open('xb').write(format_catalog(dict(
        schema=2,scope='Pinned feature-byte recipes of the selections with photo-lut; patch indices continue the catalogue of base.',
        base=dict(file='resources/combinations.json',sha256=hashlib.sha256(base).hexdigest(),patches=len(rows)),
        profiles=lut,patches=overlay)).encode())

if __name__=='__main__':main()
