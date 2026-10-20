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

    def balanced(self,text,weight,size,width,max_lines=3):
        """Fewest lines that fit, then the split with the narrowest widest line."""
        from itertools import combinations
        words=text.split()
        for n in range(1,min(max_lines,len(words))+1):
            best=None
            for cuts in combinations(range(1,len(words)),n-1):
                bounds=(0,)+cuts+(len(words),)
                lines=[' '.join(words[a:b]) for a,b in zip(bounds,bounds[1:])]
                widest=max(self.width(line,weight,size) for line in lines)
                if widest<=width and (best is None or widest<best[0]):best=(widest,lines)
            if best:return best[1]
        return None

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


STEP_ICONS=('capture','stage','check')

# Metricer slide defaults (Jame, 20 Oct 2026, matching the C-01/C-02 samples): soft lavender waves
# on near-white, never dark purple. Sinar weights per element; Inter only for glyphs Sinar lacks.
WAVE_BASE,WAVE_LIGHT,WAVE_MAIN,WAVE_DEEP,WAVE_FOOT='#FDFDFE','#F3F1FE','#EDEBFD','#E0DBFD','#FEFEFE'
WAVE_DEEP_AT=.75
STEP_WEIGHTS={'heading':'bold','description':'regular','pill':'semibold','step':'bold','cta':'bold'}
HEADING_INK,HEADING_ACCENT,DESCRIPTION_INK='#07080D','#635BFF','#5D6070'


def _icon(draw,kind,cx,cy,r,ink):
    """Simple conceptual icons drawn at 2x; never product UI or evidence of results."""
    if kind=='capture':
        draw.ellipse((cx-r*.22,cy-r*.62,cx+r*.22,cy-r*.18),fill=ink)
        draw.pieslice((cx-r*.42,cy-r*.16,cx+r*.42,cy+r*.5),180,360,fill=ink)
        draw.rounded_rectangle((cx-r*.58,cy+r*.12,cx+r*.58,cy+r*.58),radius=r*.12,fill='#FFFFFF',outline=ink,width=int(r*.09))
        draw.line((cx-r*.58,cy+r*.3,cx-r*.2,cy+r*.3,cx-r*.12,cy+r*.4,cx+r*.12,cy+r*.4,cx+r*.2,cy+r*.3,cx+r*.58,cy+r*.3),fill=ink,width=int(r*.08),joint='curve')
    elif kind=='stage':
        d=r*.24
        draw.ellipse((cx-r*.62-d,cy-d,cx-r*.62+d,cy+d),fill='#FFFFFF',outline=ink,width=int(r*.09))
        draw.ellipse((cx+r*.62-d,cy-d,cx+r*.62+d,cy+d),fill=ink)
        draw.line((cx-r*.3,cy,cx+r*.24,cy),fill=ink,width=int(r*.1))
        draw.polygon(((cx+r*.36,cy),(cx+r*.16,cy-r*.15),(cx+r*.16,cy+r*.15)),fill=ink)
        for i in range(7):
            from math import cos,sin,pi
            a=pi+pi*i/6;dot=r*.045
            draw.ellipse((cx+cos(a)*r*.5-dot,cy-r*.12+sin(a)*r*.38-dot,cx+cos(a)*r*.5+dot,cy-r*.12+sin(a)*r*.38+dot),fill='#A9A3FF')
    else:
        draw.ellipse((cx-r*.48,cy-r*.48,cx+r*.48,cy+r*.48),fill=ink)
        draw.line((cx-r*.22,cy+r*.01,cx-r*.05,cy+r*.18,cx+r*.24,cy-r*.16),fill='#FFFFFF',width=int(r*.11),joint='curve')


def _centre_feature(canvas, a, b):
    """True when the lower centre column departs from a smooth blend of its sides (median row)."""
    g=canvas.convert('L').resize((canvas.width//6,canvas.height//6));px=g.load();A,B=a//6,b//6;devs=[]
    for y in range(int(g.height*.35),g.height):
        l=sum(px[x,y] for x in range(A-6,A))/6;r=sum(px[x,y] for x in range(B,B+6))/6
        devs.append(max(abs(px[x,y]-(l+(r-l)*(x-A)/(B-A))) for x in range(A,B)))
    return sorted(devs)[len(devs)//2]>30


def _lavender_waves(canvas):
    """Recolour the generated waves into the light palette: the wave shapes stay, depth is capped.

    Luminance is normalised against the lower half, so the darkest wave maps to the deep band and
    the lightest ground to near-white. Only the band around 75% down may reach the deep tone, and
    the foot fades to near-white.
    """
    from PIL import Image, ImageChops, ImageFilter
    W,H=canvas.size
    lum=canvas.convert('L').filter(ImageFilter.GaussianBlur(2))
    hist=lum.crop((0,H//2,W,H)).histogram();total=sum(hist)
    def percentile(p):
        seen=0
        for v,c in enumerate(hist):
            seen+=c
            if seen>=total*p:return v
    lo,hi=percentile(.1),percentile(.9)
    t=lum.point(lambda v:round(255*max(0,min(1,(hi-v)/max(1,hi-lo)))**.5))
    def cap(y):
        f=y/(H-1)
        return (.66+.34*max(0,1-abs(f-WAVE_DEEP_AT)/.1))*min(1,max(0,(1-f)/.08))
    envelope=Image.new('L',(1,H));envelope.putdata([round(255*cap(y)) for y in range(H)])
    t=ImageChops.multiply(t,envelope.resize((W,H)))
    stops=[(0,WAVE_BASE),(.33,WAVE_LIGHT),(.66,WAVE_MAIN),(1,WAVE_DEEP)]
    rgb=[tuple(int(c[i:i+2],16) for i in (1,3,5)) for _,c in stops]
    luts=[[],[],[]]
    for v in range(256):
        f=v/255;k=max(i for i,(at,_) in enumerate(stops[:-1]) if f>=at)
        u=(f-stops[k][0])/(stops[k+1][0]-stops[k][0])
        for ch in range(3):luts[ch].append(round(rgb[k][ch]+(rgb[k+1][ch]-rgb[k][ch])*u))
    waves=Image.merge('RGB',[t.point(lut) for lut in luts])
    foot=Image.new('L',(1,H));foot.putdata([round(255*min(1,max(0,(y/(H-1)-.94)/.06))) for y in range(H)])
    return Image.composite(Image.new('RGB',(W,H),WAVE_FOOT),waves,foot.resize((W,H)))


def title_case(text: str) -> str:
    """Display transform for headings: each word starts with a capital; other letters are kept."""
    return ' '.join(w[:1].upper()+w[1:] for w in text.split(' '))


def compose_steps(background: bytes, slide: dict, assets: Assets, destination: Path) -> dict:
    """P3-style labelled three-step draft: exact copy, exact structured diagram labels, original Met.

    Every rendered word comes from the selected slide; nothing is inferred from the visual
    direction. Clipping is refused instead of dropping words.
    """
    from PIL import Image, ImageDraw, ImageFilter, ImageOps
    Image.MAX_IMAGE_PIXELS = 9_000_000
    heading,description,cta=(slide.get(k,'') for k in ('heading','description','cta'))
    if any(not isinstance(t,str) or len(t)>2000 or '\u2014' in t for t in (heading,description,cta)) or not heading.strip():
        raise CompositionError('invalid selected image copy')
    diagram=slide.get('diagram')
    if not isinstance(diagram,dict) or set(diagram)!={'label','steps'} or not isinstance(diagram['steps'],list) or len(diagram['steps'])!=3:
        raise CompositionError('labelled steps need a workflow label and exactly three step labels')
    label,steps=diagram['label'],diagram['steps']
    if any(not isinstance(t,str) or not t.strip() or len(t)>40 or '\u2014' in t for t in [label]+steps):
        raise CompositionError('invalid workflow label or step label')
    if destination.exists():
        raise CompositionError('never overwrite an image artifact')
    W,H,M=1080,1350,68
    with Image.open(io.BytesIO(background)) as source:
        if source.format not in ('PNG','JPEG','WEBP') or source.width*source.height>9_000_000:
            raise CompositionError('unsupported generated image')
        canvas=ImageOps.fit(source.convert('RGB'),(W,H),method=Image.Resampling.LANCZOS)
    # When the generated scene has its own centre feature (which the cards would half cover),
    # refill that column with mirrored waves from either side. A waves-only background is left
    # untouched, since mirroring it only adds seams. A graded wash then keeps the copy quiet.
    a,b,fade=300,W-300,60;span=(b-a)//2+fade
    bridged=_centre_feature(canvas,a,b)
    if bridged:
        left=canvas.crop((a-span,0,a,H)).transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        right=canvas.crop((b,0,b+span,H)).transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        lfill,rfill=Image.new('RGB',(b-a,H)),Image.new('RGB',(b-a,H))
        lfill.paste(left,(0,0));rfill.paste(right,(b-a-span,0))
        mask=Image.new('L',(b-a,H),255);mask.paste(0,(0,0,b-a-span,H))
        mask.paste(Image.linear_gradient('L').rotate(90,expand=True).transpose(Image.Transpose.FLIP_LEFT_RIGHT).resize((2*fade,H)),(b-a-span,0))
        canvas.paste(Image.composite(rfill,lfill,mask),(a,0))
        band=(a-40,0,b+40,H);soft=canvas.crop(band).filter(ImageFilter.GaussianBlur(16))
        feather=Image.new('L',(b-a+80,H),255);feather.paste(0,(0,0,40,H));feather.paste(0,(b-a+40,0,b-a+80,H))
        canvas.paste(soft,band[:2],feather.filter(ImageFilter.GaussianBlur(14)))
    canvas=_lavender_waves(canvas)
    wash=Image.linear_gradient('L').resize((W,H)).point(lambda v:255 if v<121 else max(0,int(255-(v-121)*3.6)))
    canvas=Image.composite(Image.new('RGB',(W,H),WAVE_BASE),canvas,wash).convert('RGBA')
    typography=Type(assets);wt=STEP_WEIGHTS
    shown=title_case(heading)
    mascot_size=150
    sub_size,sub_lead=40,52
    description_lines=typography.wrap(description,wt['description'],sub_size,W-2*M) if description else []
    if len(description_lines)>3:raise CompositionError('subheading exceeds three readable lines')
    card_w=(W-2*M-2*40)//3
    step_lines=[typography.balanced(s,wt['step'],32,card_w-40,2) for s in steps]
    if any(lines is None for lines in step_lines):raise CompositionError('diagram step label cannot fit its card')
    card_h=196+max(len(l) for l in step_lines)*38+30
    if cta and typography.width(cta,wt['cta'],40)>W-2*M-128:raise CompositionError('CTA too wide for the button')
    for size in range(124,63,-2):
        lines=typography.balanced(shown,wt['heading'],size,W-2*M,3)
        if not lines:continue
        lead=int(size*1.0)
        top=40+mascot_size+20 if typography.width(lines[0],wt['heading'],size)>W-2*M-mascot_size-24 else 120
        heading_end=top+int(size*.74)+(len(lines)-1)*lead
        sub_end=heading_end+(30+sub_size+(len(description_lines)-1)*sub_lead if description_lines else 0)
        pill_top=sub_end+46
        cards_top=pill_top+60+26
        cta_top=cards_top+card_h+52
        end=cta_top+(100 if cta else 0)
        if end<=H-64:break
    else:raise CompositionError('copy and diagram cannot fit without changing selected copy')
    # Shapes are drawn at 2x and downsampled so edges stay clean.
    layer=Image.new('RGBA',(W*2,H*2),(0,0,0,0));shapes=ImageDraw.Draw(layer)
    shadow=Image.new('RGBA',(W*2,H*2),(0,0,0,0));glow=ImageDraw.Draw(shadow)
    x2=lambda *v:tuple(int(n*2) for n in v)
    cards=[(M+i*(card_w+40),cards_top) for i in range(3)]
    for x,y in cards:
        glow.rounded_rectangle(x2(x+6,y+18,x+card_w-6,y+card_h+8),radius=56,fill=(99,91,255,46))
    if cta:
        bw=max(380,int(typography.width(cta,wt['cta'],40))+128);bx=(W-bw)//2
        glow.rounded_rectangle(x2(bx+16,cta_top+22,bx+bw-16,cta_top+108),radius=52,fill=(99,91,255,110))
    shadow=shadow.filter(ImageFilter.GaussianBlur(40))
    for i,(x,y) in enumerate(cards):
        shapes.rounded_rectangle(x2(x,y,x+card_w,y+card_h),radius=56,fill=(255,255,255,238),outline=(231,228,250,255),width=2)
        cx,cy=x+card_w/2,y+34+66
        shapes.ellipse(x2(cx-66,cy-66,cx+66,cy+66),fill='#EEECFF')
        _icon(shapes,STEP_ICONS[i],cx*2,cy*2,96,'#635BFF')
    for x,y in cards[:2]:
        ax,ay=x+card_w+20,cards_top+100
        shapes.ellipse(x2(ax-24,ay-24,ax+24,ay+24),fill='#FFFFFF',outline=(231,228,250,255),width=2)
        shapes.line(x2(ax-10,ay,ax+8,ay),fill='#635BFF',width=7)
        shapes.polygon((x2(ax+12,ay)+x2(ax+2,ay-9)+x2(ax+2,ay+9)),fill='#635BFF')
    pw=int(typography.width(label,wt['pill'],28))+56;px=(W-pw)//2
    if pw>W-2*M:raise CompositionError('workflow label too wide for its pill')
    shapes.rounded_rectangle(x2(px,pill_top,px+pw,pill_top+60),radius=60,fill='#ECEAFF')
    if cta:shapes.rounded_rectangle(x2(bx,cta_top,bx+bw,cta_top+100),radius=52,fill='#635BFF')
    canvas.alpha_composite(shadow.resize((W,H),Image.Resampling.LANCZOS))
    canvas.alpha_composite(layer.resize((W,H),Image.Resampling.LANCZOS))
    # Original Met is alpha-composited unaltered: no crop, recolour or blend. An opaque
    # original keeps its own ground and is reported for review instead of being edited.
    with Image.open(io.BytesIO(assets.bytes('asset.mascot.met'))) as mascot:
        opaque='A' not in mascot.getbands() and 'transparency' not in mascot.info
        mascot=mascot.convert('RGBA')
        opaque=opaque or mascot.getchannel('A').getextrema()[0]==255
        mascot.thumbnail((mascot_size,mascot_size),Image.Resampling.LANCZOS)
        canvas.alpha_composite(mascot,(W-M-mascot.width,40))
    draw=ImageDraw.Draw(canvas)
    baseline=top+int(size*.74)
    for i,line in enumerate(lines):
        typography.draw(draw,(M,baseline),line,wt['heading'],size,HEADING_INK if i<len(lines)-1 or len(lines)==1 else HEADING_ACCENT)
        baseline+=lead
    baseline+=30-lead+sub_size
    for line in description_lines:
        typography.draw(draw,(M,baseline),line,wt['description'],sub_size,DESCRIPTION_INK);baseline+=sub_lead
    def centred(text,weight,size,cx,y,fill):
        typography.draw(draw,(int(cx-typography.width(text,weight,size)/2),y),text,weight,size,fill)
    centred(label,wt['pill'],28,W/2,pill_top+40,'#4B43D9')
    tallest=max(len(l) for l in step_lines)
    for (x,y),lines_ in zip(cards,step_lines):
        offset=(tallest-len(lines_))*19
        for j,line in enumerate(lines_):centred(line,wt['step'],32,x+card_w/2,y+196+offset+j*38+6,'#07080D')
    if cta:centred(cta,wt['cta'],40,W/2,cta_top+64,'#FFFFFF')
    destination.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
    canvas.convert('RGB').save(destination,format='PNG',optimize=True)
    destination.chmod(0o600)
    metadata={'width':W,'height':H,'format':'PNG','review_status':'draft',
              'layout':'P3 labelled three-step draft; no approved exact template ID',
              'selected_text':rendered_text(slide),
              'heading_display':shown,'heading_case':'title (display transform; selected_text keeps the frozen copy)',
              'heading_lines':lines,'heading_size':size,'description_lines':description_lines,
              'font_weights':dict(wt),'wave_palette':[WAVE_BASE,WAVE_LIGHT,WAVE_MAIN,WAVE_DEEP,WAVE_FOOT],
              'fallback_font':'Inter','fallback_glyphs':sorted(typography.fallback_glyphs),
              'font_sha256':{a:assets.entries[a]['sha256'] for a in sorted(typography.coverage)},
              'mascot_sha256':assets.entries['asset.mascot.met']['sha256'],
              'mascot_alpha':'opaque' if opaque else 'transparent','background_centre_bridged':bridged,
              'review_warnings':['original Met has an opaque background; composited unaltered, a transparent original is needed'] if opaque else [],
              'sha256':hashlib.sha256(destination.read_bytes()).hexdigest()}
    destination.with_suffix('.json').write_text(json.dumps(metadata,indent=2,ensure_ascii=False))
    destination.with_suffix('.json').chmod(0o600)
    return metadata


# Original assets each layout draws with; Inter is the reviewed fallback for unsupported glyphs.
LAYOUT_ASSETS={
    'p3-header':('asset.mascot.met','asset.font.sinar-bold','asset.font.sinar-regular','asset.font.sinar-medium','asset.font.inter-variable'),
    'p3-labelled-steps':('asset.mascot.met','asset.font.sinar-bold','asset.font.sinar-regular','asset.font.sinar-semibold',
                         'asset.font.inter-variable'),
}
LAYOUT_FIELDS={'heading','description','cta','visual_direction','required_asset_ids'}


def layout_of(slide: dict) -> str:
    """Briefs without a layout field are the original header layout; others must name a supported one."""
    if not isinstance(slide,dict):raise CompositionError('invalid selected slide')
    if set(slide)==LAYOUT_FIELDS:return 'p3-header'
    if set(slide)!=LAYOUT_FIELDS|{'layout','diagram'} or slide['layout'] not in LAYOUT_ASSETS:
        raise CompositionError('unsupported image layout')
    if (slide['layout']=='p3-labelled-steps')!=(slide['diagram'] is not None):
        raise CompositionError('layout and diagram fields disagree')
    return slide['layout']


def rendered_text(slide: dict) -> dict:
    """Every word the layout draws, frozen into the request manifest and checked on delivery."""
    text={k:slide[k] for k in ('heading','description','cta')}
    if layout_of(slide)=='p3-labelled-steps':
        text.update(workflow_label=slide['diagram']['label'],steps=list(slide['diagram']['steps']))
    return text


def render(background: bytes, slide: dict, assets: Assets, destination: Path) -> dict:
    layout=layout_of(slide)
    for aid in LAYOUT_ASSETS[layout]:assets.bytes(aid)  # missing or changed originals fail before drawing
    if layout=='p3-header':return compose(background,slide,assets,destination)
    return compose_steps(background,slide,assets,destination)
