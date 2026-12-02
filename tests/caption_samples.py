"""Two realistic clips for measuring and testing the caption fix (tests/caption_tokens.py, tests/test_caption_cost.py).

Each token is "heard" or "heard>caption" (the caption a good fix gives; "_" drops the word). The English clip is as a
speech service without punctuation hears it (lower case, numbers in words); the Urdu clip is Roman-Urdu speech that
the speech model wrote in Urdu script, with English words in it."""

ENGLISH = """so>So last week i>I tried something crazy>crazy. i>I gave myself thirty>30 days to build a business from zero
with only five>$500 hundred>_ dollars>_ and my laptop>laptop. most>Most people told me it was impossible>impossible, but here
is what actually happened>happened. in>In the first week i>I made exactly zero sales>sales, and honestly i>I almost
quit>quit. then>Then i>I changed one thing>thing. i>I stopped selling to everyone and started talking to one type of
customer>customer: small gym owners in my city>city. within>Within ten>10 days i>I had twelve>12 clients paying me
two>$200 hundred>_ dollars>_ a month each>each. that>That is two>$2,400 thousand>_ four>_ hundred>_ dollars>_ every
month from one simple idea>idea. the>The lesson is not that you need more money>money. you>You need a clearer
customer>customer. and>And that is the whole video>video, see you next time>time."""

URDU = """یار>Yaar آج>aaj میں>main آپ>aap کو>ko ایک>ek بہت>bohat زبردست>zabardast چیز>cheez بتانے>batane والا>wala
ہوں>hoon. پچھلے>Pichle ہفتے>hafte میں>main لاہور>Lahore گیا>gaya تھا>tha اور>aur وہاں>wahan میرا>mera ایک>ek دوست>dost
ہے>hai جو>jo آنلائن>online بزنس>business کرتا>karta ہے>hai. اس>Us نے>ne مجھے>mujhe بتایا>bataya کہ>ke وہ>woh ہر>har
مہینے>mahine صرف>sirf اپنے>apne فون>phone سے>se پچاس>50 ہزار>hazaar روپے>rupay کما>kama لیتا>leta ہے>hai. میں>Main
نے>ne کہا>kaha بھائی>bhai یہ>yeh کیسے>kaise ممکن>mumkin ہے>hai? اس>Us نے>ne کہا>kaha دیکھو>dekho سب>sab سے>se پہلے>pehle
تم>tum کو>ko ایک>ek اچھی>achi سکل>skill سیکھنی>seekhni ہے>hai, جیسے>jaise ویڈیو>video ایڈیٹنگ>editing یا>ya گرافک>graphic
ڈیزائن>design. پھر>Phir تم>tum اپنا>apna کام>kaam سوشل>social میڈیا>media پہ>pe ڈالو>dalo, روز>roz تھوڑا>thoda تھوڑا>thoda.
شروع>Shuru میں>mein کوئی>koi نہیں>nahi دیکھےگا>dekhega, لیکن>lekin اگر>agar تم>tum لگے>lage رہو>raho تو>to لوگ>log
خود>khud تمہارے>tumhare پاس>paas آئیںگے>aayenge. اور>Aur سب>sab سے>se ضروری>zaroori بات>baat, کبھی>kabhi بھی>bhi
ہار>haar مت>mat مانو>mano. یہ>Yeh بات>baat میرے>mere دل>dil کو>ko لگ>lag گئی>gayi, اسلیے>isliye میں>main آپ>aap
کو>ko بتا>bata رہا>raha ہوں>hoon. تو>To چلو>chalo شروع>shuru کرتے>karte ہیں>hain, ٹھیک>theek ہے>hai?"""


def parse(text: str):
    """(words as heard [{w, s, e}], the caption each one should get) from a sample above."""
    words, want = [], []
    for i, tok in enumerate(text.split()):
        heard, _, said = tok.partition(">")
        words.append({"w": heard, "s": round(i * 0.4, 2), "e": round(i * 0.4 + 0.35, 2)})
        want.append(heard if not _ else ("" if said == "_" else said))
    return words, want


def punctuated(text: str):
    """The English clip as a speech service that writes capitals and punctuation would hear it: every word already
    written the way the captions show it, except the numbers (still in words)."""
    words, want = parse(text)
    out = []
    for w, t in zip(words, want):
        heard = w["w"]
        keep = t if t and not any(ch.isdigit() for ch in t) else heard
        out.append(dict(w, w=keep))
    return out


def finished(text: str):
    """The English clip as the speech model on this machine (Whisper) usually writes it: capitals, punctuation and
    digits already in place. Nothing is left for the AI to do."""
    words, want = parse(text)
    return [dict(w, w=t) for w, t in zip(words, want) if t]
