"""Independent structural checks, using fixed firmware facts and group semantics.

No composer, assembler, linker or resource-generator imports.
"""
import struct
STRING_TABLES = 0x40A7C000   # shared language offset tables (E2: moved up from 0x40A70000)


def verify_contract(old,new,features):
    def need(ok,message):
        if not ok:raise ValueError('Composition contract: '+message)
    base=0x40160000
    read=lambda image,fmt,at:struct.unpack_from(fmt,image,at)
    framing = quality = 'video-recording' in features
    log, photo, raw, lut = (s in features for s in ('log-colour','still-photo-tools','raw-precapture','photo-lut'))
    video=framing or quality or log
    if video:
        rows,events,count=read(new,'<QQH',0x4BCC2C0)
        need((rows,events,count)==(0x40A30000,0x40A31000,45 if quality else 44),'video menu allocation/count')
        ids=[read(new,'<I',rows-base+44*i+24)[0] for i in range(count)]
        original=[read(old,'<I',0x3AA4758+44*i+24)[0] for i in range(44)]
        need(len(ids)==len(set(ids)) and set(ids)==set(original)|({0x315A} if quality else set()),'video menu items')
        if log:need(ids.index(0x2E38)==ids.index(0x2FC1)+1,'Log after file type')
        if quality:need(ids.index(0x311B)==ids.index(0x3118)+1 and ids.index(0x315A)==ids.index(0x311B)+1,'quality rows order')
        for enabled,site,item,load in ((log,0x40572940,0x2E38,0x40572930),(quality,0x4057295C,0x311B,0x4057294C),(framing,0x40572978,0x310F,0x40572968)):
            need(new[load-base:load-base+4]==old[load-base:load-base+4],f'original hidden-item identity {item:#x}')
            need(new[site-base:site-base+4]==(bytes.fromhex('02008052') if enabled else old[site-base:site-base+4]),f'visibility {item:#x}')
        mask=read(new,'<I',0x40980F00-base)[0]
        need(mask==int(framing)+2*int(quality)+4*int(log),'shared feature mask')
        ptrs=read(new,'<4Q',0x40980F08-base)
        need([bool(p) for p in ptrs]==[quality,quality,framing,log],'shared callback presence')
        need(0x40980000<=read(new,'<Q',0x4BF3A80)[0]<0x40980F00,'shared refresh entry')
    else:
        need(new[0x4BCC2B0:0x4BCC300]==old[0x4BCC2B0:0x4BCC300],'photo-only video page preservation')
        need(new[0xEB62EC:0xEB62F0]==old[0xEB62EC:0xEB62F0],'photo-only bank preservation')
    # 36 offset arrays: native text offsets are byte-for-byte retained, added IDs
    # are present exactly for their selected modules. String IDs stay fixed across masks.
    ranges=[(3137,3142,framing),(3142,3147,photo),(3147,3153,quality),
            (3153,3161,framing),(3161,3217,quality),(3217,3225,log),(3225,3234,framing),(3234,3238,photo),(3238,3250,photo)]
    # The open-gate E1/E2 strings extend the table only with framing. Photo LUT strings follow one
    # boundary id (3250) and live in its runtime-rewritten text blocks (English, Simplified and
    # Traditional Chinese); they end the table.
    entries=3264 if lut else (3251 if photo else (3235 if framing else 3226))
    for language in range(36):
        table=read(new,'<Q',0x311C5A0+8*language)[0]
        original_table=read(old,'<Q',0x311C5A0+8*language)[0]
        if not (photo or video or lut):
            need(table==original_table,'RAW-only keeps factory language directory')
            continue
        need(table==STRING_TABLES+language*entries*4,'language table position')
        offsets=read(new,f'<{entries}i',table-base)
        need(offsets[:3137]==read(old,'<3137i',original_table-base),'native string offsets')
        blob=read(new,'<Q',0x387AF58+8*language)[0]
        for lo,hi,enabled in ranges:
            if hi>entries-1:continue
            for ident in range(lo,hi):
                a,b=blob+offsets[ident],blob+offsets[ident+1]
                need(0x40A50000<=a<=b<=STRING_TABLES,'added string bounds')
                need(bool(b-a)==enabled,'selected string presence')
                new[a-base:b-base].decode('utf-16le')
        if lut:
            need(0x40A50000<=blob+offsets[3250]<=STRING_TABLES,'shared string end')
            block=0x40B69000+0x800*(1 if language==8 else 2 if language==9 else 0)
            for ident in range(3251,3263):
                a,b=blob+offsets[ident],blob+offsets[ident+1]
                need(block<=a<b<=block+0x800 and a%2==0 and b%2==0,'photo LUT string bounds')
                new[a-base:b-base].decode('utf-16le')
    # Photo shooting menu: an unselected custom row stays hidden (0x2CAA photo-lut, 0x2C13 pixel shift).
    hidden=[item for item,shown in ((0x2CAA,lut),(0x2C13,photo)) if not shown]
    need(new[0x479704:0x479708]==struct.pack('<I',0xD28EF181 if hidden==[0x2C13] else 0xD28EF101),'photo menu hide list')
    need(new[0x479714:0x479718]==(struct.pack('<I',0x52800002|len(hidden)<<5) if len(hidden)<2 else old[0x479714:0x479718]),'photo menu hide count')
    refresh=read(new,'<Q',0x4BF1690)[0]
    need(0x40B50000<=refresh<0x40B68000 if lut else 0x40990000<=refresh<0x409D8000 if photo else refresh==0x405D9808,'photo menu refresh owner')
    if lut:
        item=read(new,'<11I',0x3C6F790+2*44)
        need(item[6]==0x2CAA and item[0]==item[2]==3251 and item[1]==3252 and item[5]==3253,'photo LUT row')
        events=[read(new,'<4Q',0x3CA94A0+32*i) for i in range(12)]
        need([e[3] for e in events if e[0] in (0x286,0x29F,0x2AE)]==[0xF8]*3,'photo LUT row opens state 0xf8')
        callbacks,page=read(new,'<Q',0x4C059C0+40)[0],read(new,'<Q',0x4C059C0+80)[0]
        need(0x40B68000<=callbacks<0x40B69000 and 0x40B68000<=page<0x40B69000,'photo LUT option page')
    # Log looks: the still-develop and live-view colour builder calls reach photo LUT code, and the five
    # colour-chain sites enter its lane hooks, which fall back to log-colour's hooks or the native code.
    def target(site):
        word=read(new,'<I',site-base)[0]
        return word>>26,site+(((word&0x3FFFFFF)^0x2000000)-0x2000000)*4
    for site in (0x41053C50,0x41053DA0,0x41052C14,0x41052E04):
        kind,to=target(site)
        need(kind==0x25 and 0x40B50000<=to<0x40B68000 if lut else new[site-base:site-base+4]==old[site-base:site-base+4],
             'photo LUT colour build call')
    for site in (0x4111A508,0x4111A6D4,0x41116CB4,0x41116010,0x4111A198):
        kind,to=target(site)
        need(kind==5 and 0x40B50000<=to<0x40B68000 if lut else kind==5 and 0x40B00000<=to<0x40B08000 if log
             else new[site-base:site-base+4]==old[site-base:site-base+4],'colour chain site owner')
    if not lut:need(not any(new[0x40B50000-base:0x40B6E000-base]),'photo LUT region unused')
    loader=read(new,'<II',0x1024D8C)
    end=((loader[0]>>5)&65535)|(((loader[1]>>5)&65535)<<16)
    if video or photo or lut:
        need(0x40AE2000<=end<=0x40C00000 and end%4096==0,'copy boundary covers resources')
    else:
        # The 228-byte RAW recording menu starts at 0x409F9000 and needs the next page.
        need(end==0x409FA000,'RAW-only loader')
    need((new[0xE0FE90:0xE0FE94]!=old[0xE0FE90:0xE0FE94])==raw,'pre-capture hook ownership')
    for va in (0x40EC8D24,0x40EC8D28,0x406C2304,0x410B7C64):
        at = va-base
        need((new[at:at+4]!=old[at:at+4])==photo,'photo capture hook ownership')
    for state, present in ((0xAB,photo),(0x17D,quality)):
        pos = 0x4BFFCC0+96*state
        for delta in (40,80):
            need((new[pos+delta:pos+delta+8]!=old[pos+delta:pos+delta+8])==present,'submenu ownership')
    if photo:
        need(end>=0x40BA0000,'crop data and zero-state loader floor')
        need(read(new,'<Q',0x4DA1288)[0]==0x40B91040,'fixed C-low geometry pointer')
        need(read(new,'<H',0x40B91040-base+10)[0]==576,'fixed crop height')
        groups = read(new,'<II',0x40B80000-base+44*2)
        need(groups[0]==3238 and read(new,'<I',0x40B80000-base+44*5)[0]==3239,'crop label references')
        for row,icon in ((5,0x7110),(6,0x7111)):
            need(read(new,'<I',0x40B80000-base+44*row+20)[0]==icon,'still menu icon')
        need(read(new,'<H',0x40B84000-base+0x140)[0]==0x100,'still icon descriptors')
        need(read(new,'<H',0x4BD79D0+32)[0]==7,'crop menu row count')
        need(new[0x409ED000-base:0x409F0000-base]==bytes(0x3000),'pixel shift initial worker state')
    if log:need(end>=0x40B50000 and not any(new[0x40B0E000-base:0x40B0F100-base]),'Log private state initialized')
    if lut:need(end>=0x40B6E000 and not any(new[0x40B6B000-base:0x40B6E000-base]),'Photo LUT private state and develop pages initialized')
    if quality:need(new[0x40A40000-base]==0,'star force initially clear')
    if framing:need(not any(new[0x4097F000-base:0x40980000-base]),'AP state initialized')
    if framing:
        need(not any(new[0x4096F000-base:0x40970000-base]),'open-gate private state initialized')
        need(read(new,'<H',0x4B13000+0xA028C1690-0xA02808000)[0]==11,'video file type page: 11 rows')
    # v0.5.1, video recording only: the local movie output slot holds one 1280x848 NV12 frame, and both 4.1K 3:2
    # AF geometry calls enter the fix unit in the open-gate code tail. Without the group both stay stock.
    lo,hi=read(new,'<I',0x40CF4620-base)[0],read(new,'<I',0x40CF4630-base)[0]
    need(lo&0xFFE0001F==0x5280000D and hi&0xFFE0001F==0x72A0000D,'movie output slot instruction shape')
    need(((lo>>5)&65535)|(((hi>>5)&65535)<<16)==(0x18D800 if framing else 0x151800),'movie output slot size')
    for site in (0x41055AC0,0x410567DC):
        word=read(new,'<I',site-base)[0]
        target=site+(((word&0x3FFFFFF)^0x2000000)-0x2000000)*4
        need((word>>26==0x25 and target==0x40968000) if framing else new[site-base:site-base+4]==old[site-base:site-base+4],
             '4.1K 3:2 AF geometry entry')
    return dict(status='PASS',video_menu=video,photo_menu_hidden=[hex(i) for i in hidden],
                language_tables=36 if photo or video or lut else 0,offsets_per_language=entries if photo or video or lut else 3137,
                exact_group_visibility=True,zero_state=True,loader_end=hex(end))
