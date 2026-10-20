"""Exact-copy composition using reviewed original assets, outside image generation.

This is a draft layout in the approved P3 starting direction, never an approved
new template. Assets/brand facts remain private; this module contains procedures.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


class CompositionError(ValueError):
    pass


@dataclass
class Assets:
    root: Path
    entries: dict

    @classmethod
    def load(cls, registry: Path):
        data = json.loads(registry.read_text())
        if data.get('status') != 'approved' or not isinstance(data.get('assets'), dict):
            raise CompositionError('an approved original-asset registry is required')
        obj = cls(registry.parent.resolve(), data['assets'])
        for aid in obj.entries:
            obj.bytes(aid)
        return obj

    def bytes(self, asset_id: str) -> bytes:
        e = self.entries.get(asset_id)
        if not isinstance(e, dict):
            raise CompositionError('missing approved asset: '+asset_id)
        rel = PurePosixPath(e['path'])
        if rel.is_absolute() or '..' in rel.parts or not rel.parts:
            raise CompositionError('asset path escapes its registry')
        p = self.root
        for part in rel.parts:
            p = p/part
            if p.is_symlink():
                raise CompositionError('asset symlinks are refused')
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > 16_000_000:
                raise CompositionError('invalid or oversized original asset')
            with os.fdopen(fd, 'rb', closefd=False) as f:
                raw = f.read(16_000_001)
        finally:
            os.close(fd)
        if hashlib.sha256(raw).hexdigest() != e.get('sha256'):
            raise CompositionError('original asset checksum changed: '+asset_id)
        return raw


class Type:
    def __init__(self, assets: Assets):
        self.assets = assets
        self.cache = {}
        self.coverage = {}
        self.fallback_glyphs = set()

    def font(self, weight: str, size: int, fallback=False):
        from PIL import ImageFont
        aid = 'asset.font.inter-variable' if fallback else 'asset.font.sinar-'+weight
        key=(aid,size,weight)
        if key not in self.cache:
            font=ImageFont.truetype(io.BytesIO(self.assets.bytes(aid)),size)
            if fallback:
                axes = font.get_variation_axes()
                values=[]
                for axis in axes:
                    value={'bold':700,'semibold':600,'medium':500,'regular':400}[weight] if b'Weight' in axis['name'] else axis['default']
                    values.append(max(axis['minimum'], min(value, axis['maximum'])))
                font.set_variation_by_axes(values)
            self.cache[key]=font
        return self.cache[key]

    def supports(self, weight: str, ch: str, fallback=False):
        from fontTools.ttLib import TTFont
        aid='asset.font.inter-variable' if fallback else 'asset.font.sinar-'+weight
        if aid not in self.coverage:
            with TTFont(io.BytesIO(self.assets.bytes(aid))) as font:
                self.coverage[aid] = set((font.getBestCmap() or {}).keys())
        return ord(ch) in self.coverage[aid] or ch.isspace()

    def runs(self, text, weight, size):
        runs=[]
        for ch in text:
            fallback=not self.supports(weight,ch)
            if fallback and not self.supports(weight,ch,True):
                raise CompositionError(f'no approved glyph for U+{ord(ch):04X}')
            if fallback: self.fallback_glyphs.add(ch)
            if runs and runs[-1][0]==fallback: runs[-1]=(fallback,runs[-1][1]+ch)
            else:runs.append((fallback,ch))
        return [(self.font(weight,size,fallback),chunk) for fallback,chunk in runs]

    def width(self,text,weight,size):
        return sum(font.getlength(chunk) for font,chunk in self.runs(text,weight,size))

    def draw(self,draw,xy,text,weight,size,fill):
        x,y=xy
        for font,chunk in self.runs(text,weight,size):
            draw.text((x,y),chunk,font=font,fill=fill,anchor='ls')
            x+=font.getlength(chunk)

    def wrap(self,text,weight,size,width):
        result=[]
        for paragraph in text.split('\n'):
            current=''
            for word in paragraph.split():
                test=(current+' '+word).strip()
                if self.width(test,weight,size)>width:
                    if not current or self.width(word,weight,size)>width:
                        raise CompositionError('unbreakable text exceeds the approved column')
                    result.append(current);current=word
                else:current=test
            result.append(current)
        return result


def compose(background: bytes, slide: dict, assets: Assets, destination: Path) -> dict:
    """Draw exact selected copy and original mascot; refuse clipping instead of dropping words."""
    from PIL import Image, ImageDraw, ImageOps
    Image.MAX_IMAGE_PIXELS = 9_000_000
    heading,description,cta=(slide.get(k,'') for k in ('heading','description','cta'))
    if any(not isinstance(t,str) or len(t)>2000 or '\u2014' in t for t in (heading,description,cta)) or not heading.strip():
        raise CompositionError('invalid selected image copy')
    if destination.exists():
        raise CompositionError('never overwrite an image artifact')
    with Image.open(io.BytesIO(background)) as source:
        if source.format not in ('PNG','JPEG','WEBP') or source.width*source.height>9_000_000:
            raise CompositionError('unsupported generated image')
        canvas=ImageOps.fit(source.convert('RGB'),(1080,1350),method=Image.Resampling.LANCZOS).convert('RGBA')
    # Quiet header guarantees phone-readable copy while preserving the lower illustration.
    draw=ImageDraw.Draw(canvas)
    draw.rectangle((0,0,1080,635),fill='#FAFAFB')
    typography=Type(assets)
    width=944
    description_lines=typography.wrap(description,'regular',42,width) if description else []
    if len(description_lines)>3:raise CompositionError('subheading exceeds three readable lines')
    for size in range(108,59,-2):
        lines=typography.wrap(heading,'bold',size,width)
        end=230+size+len(lines)*int(size*1.08)+5+len(description_lines)*54
        if len(lines)<=3 and end<=625:break
    else:raise CompositionError('heading cannot fit without changing selected copy')
    baseline=230+size
    for i,line in enumerate(lines):
        typography.draw(draw,(68,baseline),line,'bold',size,'#07080D' if i==0 else '#635BFF')
        baseline+=int(size*1.08)
    baseline+=5
    for line in description_lines:
        typography.draw(draw,(68,baseline),line,'regular',42,'#737786');baseline+=54
    if baseline>625:raise CompositionError('copy overlaps the explanatory visual')
    # Original Met is composited as-is, not generated/redrawn.
    with Image.open(io.BytesIO(assets.bytes('asset.mascot.met'))) as mascot:
        mascot=mascot.convert('RGBA');mascot.thumbnail((165,165),Image.Resampling.LANCZOS)
        canvas.alpha_composite(mascot,(1080-68-mascot.width,35))
    if cta:
        text_width=typography.width(cta,'medium',38)
        if text_width>680:raise CompositionError('CTA too wide for the medium button')
        button_width=int(text_width+100);x=(1080-button_width)//2
        draw.rounded_rectangle((x,1210,x+button_width,1290),radius=22,fill='#635BFF')
        typography.draw(draw,(x+50,1264),cta,'medium',38,'#FFFFFF')
    destination.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
    canvas.convert('RGB').save(destination,format='PNG',optimize=True)
    destination.chmod(0o600)
    metadata={'width':1080,'height':1350,'format':'PNG','review_status':'draft',
              'layout':'P3 starting-direction draft; no approved exact template ID',
              'selected_text':{'heading':heading,'description':description,'cta':cta},
              'heading_lines':lines,'description_lines':description_lines,
              'fallback_font':'Inter','fallback_glyphs':sorted(typography.fallback_glyphs),
              'mascot_sha256':assets.entries['asset.mascot.met']['sha256'],
              'sha256':hashlib.sha256(destination.read_bytes()).hexdigest()}
    destination.with_suffix('.json').write_text(json.dumps(metadata,indent=2,ensure_ascii=False))
    destination.with_suffix('.json').chmod(0o600)
    return metadata
