import collections, sys
for kind in ('cpu','gil'):
    total=0; leaf=collections.Counter(); mod=collections.Counter()
    for line in open(f'{sys.argv[1]}/{kind}.txt', encoding='utf-8-sig'):
        stack,_,n=line.rstrip().rpartition(' '); n=int(n); total+=n
        fr=stack.split(';'); l=fr[-1]; leaf[l]+=n
        s=stack
        for name,keys in (('codificar vídeo',('h264.py','vpx.py')),('descriptografia/pacotes PSN',('crypt.py','av.py','stream_packets.py','takion','rudp','media.py (psn)','stream.py')),
                          ('decodificar',('receiver',)),('envio RTP/SRTP/DTLS',('rtcrtpsender','rtcdtls','rtp.py','srtp','rtcice','ice.py')),('áudio',('opus','Audio','audio')),
                          ('laço asyncio',('base_events','windows_events','proactor','selector'))):
            if any(k in s for k in keys): mod[name]+=n; break
        else: mod['outros']+=n
    print(f'== {kind}: {total} amostras em 60 s a 49 Hz = {total/(60*49):.2f} thread(s) em Python' + (' (ocupação do GIL)' if kind=='gil' else ''))
    for k,v in mod.most_common(): print(f'   {k:30} {100*v/total:5.1f}%')
    print('   -- funções no topo')
    for k,v in leaf.most_common(14): print(f'   {100*v/total:5.1f}% {k[:120]}')
