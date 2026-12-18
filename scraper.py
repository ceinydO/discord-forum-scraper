#!/usr/bin/env python3
"""
Discord forum scraper: otwiera kolejne tematy forum, robi zrzut ekranu,
zapisuje metadane (tytul, liczba zdjec, linki do zdjec) i opcjonalnie pobiera
zalaczone zdjecia, zeby filtr mogl je pozniej ocenic.

Tryby:
  app     - podlacza sie do uruchomionej aplikacji Discord (port debugowania 9222)
  browser - wlasne okno Chromium z zapisanym profilem (najpierw: python scraper.py login)

Przyklad:
  python scraper.py scrape --forum "https://discord.com/channels/111/222" --tryb app --limit 150
"""
import argparse
import asyncio
import csv
import random
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from playwright.async_api import TimeoutError as PWTimeout
from playwright.async_api import async_playwright

PROFIL = Path(__file__).parent / "profil_przegladarki"
CHANNEL_RE = re.compile(r"/channels/(\d+|@me)/(\d+)")
POLA_CSV = ["plik", "thread_id", "tytul", "tagi", "url", "liczba_zdjec",
            "zdjecia_url", "zalaczniki_pliki", "status", "czas"]

# ---------------------------------------------------------------- JS helpers

JS_TAGI = r"""
const tagiW = (root, pomin) => {
  // tagi forum maja klasy zaczynajace sie od "tag" (tag_, tagLabel_...); bierzemy najglebsze z tekstem
  const jestTag = el => [...el.classList].some(c => /^tag/i.test(c));
  const wynik = new Set();
  let ukryte = false;
  root.querySelectorAll('[class]').forEach(el => {
    if (!jestTag(el) || (pomin && el.closest(pomin))) return;
    if ([...el.querySelectorAll('[class]')].some(d => jestTag(d) && d.innerText.trim())) return;
    const t = el.innerText.trim();
    if (/^\+\d+$/.test(t)) ukryte = true;
    else if (t && t.length <= 40) wynik.add(t);
  });
  return { tagi: [...wynik], ukryte };
};
const autorW = (li) => {
  // wiadomosc z naglowkiem ma nazwe autora; kontynuacje (kolejne wiadomosci tej samej osoby) jej nie maja
  const u = li.querySelector('[id^="message-username-"], h3 [class*="username"]');
  return u ? u.innerText.trim() : null;
};
const blokAutora = (msgs, start) => {
  // pierwszy post + kolejne wiadomosci tego samego autora, az napisze ktos inny
  const i0 = msgs.indexOf(start);
  if (i0 < 0) return start ? [start] : [];
  const autor = autorW(start);
  const wynik = [start];
  for (const li of msgs.slice(i0 + 1)) {
    const a = autorW(li);
    if (a !== null && a !== autor) break;
    wynik.push(li);
  }
  return wynik;
};
const NIE_ZDJECIE = /\/(avatars|emojis|clan-badges|guild-tag-badges|role-icons|stickers|banners|icons|avatar-decoration-presets)\//;
const zdjeciaW = (m) => {
  // zdjecia wrzucone w wiadomosci: zalaczniki, osadzone obrazki; bez awatarow, emoji, odznak
  const urls = [];
  m.querySelectorAll('img').forEach(i => {
    const src = i.getAttribute('data-safe-src') || i.currentSrc || i.src || '';
    if (!/^https?:/.test(src) || NIE_ZDJECIE.test(src)) return;
    if (/avatar|emoji|badge|sticker/i.test(i.className || '')) return;
    const cdn = /(discordapp\.(com|net)|discord\.com)/.test(src);
    const duze = Math.max(i.naturalWidth, i.width, i.getBoundingClientRect().width) >= 80;
    if ((cdn && /\/(attachments|ephemeral-attachments|external)\//.test(src)) || (duze && !cdn)) urls.push(src);
  });
  m.querySelectorAll('a[href*="/attachments/"]').forEach(a => {
    if (/\.(png|jpe?g|gif|webp|bmp|avif)(\?|$)/i.test(a.href)) urls.push(a.href);
  });
  return urls;
};
"""

JS_ZBIERZ_TEMATY = r"""
(forumId) => {
""" + JS_TAGI + r"""
  const out = new Map();
  // karty postow na forum maja atrybut data-item-id = id tematu
  document.querySelectorAll('[data-item-id]').forEach(el => {
    const id = el.getAttribute('data-item-id');
    if (!/^\d{15,22}$/.test(id) || id === forumId) return;
    const h = el.querySelector('h3, [class*="postTitle"], [class*="title"]');
    const tg = tagiW(el, null);
    out.set(id, [h ? h.innerText.trim().split('\n')[0] : '', tg.tagi, tg.ukryte]);
  });
  // zapas: linki prowadzace do kanalow/watkow
  document.querySelectorAll('a[href*="/channels/"]').forEach(a => {
    const m = a.getAttribute('href').match(/\/channels\/(?:\d+|@me)\/(\d+)/);
    if (m && m[1] !== forumId && !out.has(m[1]) && a.closest('[data-item-id]'))
      out.set(m[1], [a.innerText.trim().split('\n')[0], [], true]);
  });
  return [...out.entries()].map(([id, v]) => [id, ...v]);
}
"""

JS_PRZEWIN_LISTE = r"""
() => {
  let el = document.querySelector('[data-item-id]');
  while (el && el !== document.body) {
    const s = getComputedStyle(el);
    if ((s.overflowY === 'auto' || s.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 5) {
      const przed = el.scrollTop;
      el.scrollTop += el.clientHeight * 0.85;
      return el.scrollTop !== przed;
    }
    el = el.parentElement;
  }
  return false;
}
"""

JS_NAWIGUJ = r"""
(path) => {
  history.pushState({}, '', path);
  dispatchEvent(new PopStateEvent('popstate', { state: {} }));
}
"""

JS_DO_GORY = r"""
(tid) => {
  // przewija liste wiadomosci na sama gore; zwraca true, gdy widac pierwszy post i jestesmy na gorze
  const ol = document.querySelector('ol[data-list-id="chat-messages"]')
          || document.querySelector(`li[id^="chat-messages-${tid}-"]`)?.parentElement;
  let el = ol;
  while (el && el !== document.body) {
    const s = getComputedStyle(el);
    if ((s.overflowY === 'auto' || s.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 5) break;
    el = el.parentElement;
  }
  const startowy = document.querySelector(`li[id="chat-messages-${tid}-${tid}"]`);
  if (!el || el === document.body) return { gora: true, start: !!startowy };  // nic do przewijania
  el.scrollTop = 0;
  return { gora: el.scrollTop === 0, start: !!startowy };
}
"""

JS_POKAZ_PIERWSZY = r"""
(tid) => {
  const li = document.querySelector(`li[id="chat-messages-${tid}-${tid}"]`)
          || document.querySelector(`li[id^="chat-messages-${tid}-"]`);
  if (li) li.scrollIntoView({ block: 'start' });
  return !!li;
}
"""

JS_OBRAZY_ZALADOWANE = r"""
(tid) => {
  const imgs = [...document.querySelectorAll(`li[id^="chat-messages-${tid}-"] img`)];
  return imgs.every(i => i.complete);
}
"""

JS_INFO_TEMATU = r"""
([tid, wszystkie]) => {
""" + JS_TAGI + r"""
  const msgs = [...document.querySelectorAll(`li[id^="chat-messages-${tid}-"]`)];
  // pierwszy post tematu forum ma ID wiadomosci rowne ID tematu;
  // zapas: pierwsza wiadomosc na liscie (temat jest wczesniej przewiniety na sama gore)
  const poId = document.querySelector(`li[id="chat-messages-${tid}-${tid}"]`);
  const startowy = poId || msgs[0] || null;
  const zrodla = wszystkie ? msgs : (startowy ? [startowy] : []);
  const urls = new Set();
  for (const m of zrodla) zdjeciaW(m).forEach(u => urls.add(u));
  let tytul = '';
  const h = document.querySelector('section[class*="title"] h1, [class*="titleWrapper"] h1, h1');
  if (h) tytul = h.innerText.trim();
  if (!tytul) tytul = document.title;
  const glowny = document.querySelector('main[class*="chatContent"], [class*="chatContent"], main') || document.body;
  const tagi = tagiW(glowny, 'li[id^="chat-messages-"]').tagi;
  return { wiadomosci: msgs.length, urls: [...urls], tytul, tagi, startowy: !!startowy, poId: !!poId };
}
"""

JS_DIAGNOZA = r"""
() => {
""" + JS_TAGI + r"""
  const m = location.pathname.match(/\/channels\/(?:\d+|@me)\/(\d+)/);
  const tid = m ? m[1] : '';
  const wszystkieLi = [...document.querySelectorAll('li[id^="chat-messages-"]')];
  const msgs = wszystkieLi.filter(l => l.id.startsWith(`chat-messages-${tid}-`));
  const pierwszy = document.querySelector(`li[id="chat-messages-${tid}-${tid}"]`) || msgs[0];
  const blok = blokAutora(msgs, pierwszy);
  const wiadomosci = msgs.slice(0, 8).map(li => ({
    id: li.id.split('-').pop(), autor: autorW(li), w_bloku_autora: blok.includes(li),
    obrazki: [...li.querySelectorAll('img')].map(i => ({
      src: (i.getAttribute('data-safe-src') || i.currentSrc || i.src || '').slice(0, 140),
      klasa: ((i.className || '') + ' | rodzic: ' + (i.parentElement?.className || '')).slice(0, 100),
      rozmiar: `${i.naturalWidth}x${i.naturalHeight}`})),
    linki: [...li.querySelectorAll('a[href]')].map(a => a.href.slice(0, 140)).filter(h => /attachments|media|cdn/.test(h)),
    wykryte: zdjeciaW(li),
  }));
  return {
    adres: location.pathname, tid,
    li_wszystkie: wszystkieLi.length, li_tego_tematu: msgs.length,
    pierwsze_id: wszystkieLi.slice(0, 3).map(l => l.id),
    post_po_id: !!document.querySelector(`li[id="chat-messages-${tid}-${tid}"]`),
    wykryte_w_pierwszym_poscie: pierwszy ? zdjeciaW(pierwszy) : [],
    wiadomosci,
    // wszystkie obrazki/wideo w calym oknie (poza emoji/awatarami) i gdzie sa
    obrazy_w_oknie: [...document.querySelectorAll('img, video, [style*="background-image"]')]
      .map(e => ({ e, src: e.getAttribute('data-safe-src') || e.currentSrc || e.src || e.getAttribute('poster') ||
                     (e.style.backgroundImage || '') }))
      .filter(o => o.src && !/emoji|avatars|assets\/|role-icons|clan-badges|guild-tag/.test(o.src))
      .slice(0, 30)
      .map(o => ({ tag: o.e.tagName.toLowerCase(), src: o.src.slice(0, 140),
                   w_wiadomosci: o.e.closest('li[id^="chat-messages-"]')?.id || 'POZA WIADOMOSCIA',
                   klasa: ((o.e.className || '') + ' | rodzic: ' + (o.e.parentElement?.className || '')).slice(0, 100) })),
    ol: !!document.querySelector('ol[data-list-id="chat-messages"]'),
  };
}
"""

# ---------------------------------------------------------------- utils


def slug(txt: str, maks: int = 50) -> str:
    txt = re.sub(r"[^\w\- ]+", "", txt, flags=re.UNICODE).strip().replace(" ", "_")
    return (txt[:maks] or "bez_tytulu")


def oryginal_zalacznika(url: str) -> str:
    """media.discordapp.net/...?width=..  ->  cdn.discordapp.com/... (pelna rozdzielczosc)."""
    p = urlparse(url)
    if p.netloc != "media.discordapp.net" or "/attachments/" not in p.path:
        return url
    q = [(k, v) for k, v in parse_qsl(p.query) if k not in ("width", "height", "format", "quality")]
    return urlunparse(p._replace(netloc="cdn.discordapp.com", query=urlencode(q)))


def typ_pliku(url: str) -> str:
    """Rozszerzenie z adresu, np. 'jpg', 'gif'; '' gdy adres go nie ma."""
    nazwa = urlparse(url).path.rsplit("/", 1)[-1]
    return nazwa.rsplit(".", 1)[-1].lower() if "." in nazwa else ""


def filtruj_typy(urls, pomin, tylko):
    """--pomin-typy / --tylko-typy; 'jpg' obejmuje tez 'jpeg'."""
    norm = lambda t: "jpg" if t == "jpeg" else t  # noqa: E731
    pomin = {norm(t) for t in pomin}
    tylko = {norm(t) for t in tylko}
    wynik = []
    for u in urls:
        t = norm(typ_pliku(u))
        if t in pomin or (tylko and t not in tylko):
            continue
        wynik.append(u)
    return wynik


def unikalne_zdjecia(urls):
    """Ta sama grafika czesto wystepuje jako miniatura i link - zostaw jedna."""
    wynik, widziane = [], set()
    for u in urls:
        u = oryginal_zalacznika(u)
        klucz = urlparse(u).path
        if klucz not in widziane:
            widziane.add(klucz)
            wynik.append(u)
    return wynik


def wczytaj_gotowe(csv_path: Path):
    """(tematy juz obsluzone - ok lub pominiete, tematy z zrzutem)"""
    if not csv_path.exists():
        return set(), set()
    with csv_path.open(encoding="utf-8") as f:
        wiersze = list(csv.DictReader(f))
    ok = {r["thread_id"] for r in wiersze if r.get("status") == "ok"}
    pomin = {r["thread_id"] for r in wiersze if (r.get("status") or "").startswith("pominiety")}
    return ok | pomin, ok


def lista_arg(txt):
    return [x.strip().lower() for x in (txt or "").split(",") if x.strip()]


def decyzja_tagi(tagi, ukryte, pomin, tylko):
    """'tak' / 'nie' / '?' (czesc tagow ukryta - trzeba otworzyc temat) + powod."""
    male = [t.lower() for t in tagi]
    pasuje = lambda wzor: any(wzor in t for t in male)  # noqa: E731
    for wz in pomin:
        if pasuje(wz):
            return "nie", f"tag '{wz}'"
    if tylko and not any(pasuje(wz) for wz in tylko):
        return ("?", "") if ukryte else ("nie", "brak wymaganego tagu")
    if ukryte and pomin:
        return "?", ""
    return "tak", ""


def uaktualnij_naglowek(csv_path: Path):
    if not csv_path.exists():
        return
    with csv_path.open(encoding="utf-8") as f:
        rd = csv.DictReader(f)
        if rd.fieldnames == POLA_CSV:
            return
        wiersze = list(rd)
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=POLA_CSV, extrasaction="ignore")
        w.writeheader()
        w.writerows(wiersze)


def wczytaj_liste(path: Path):
    ids = []
    for linia in path.read_text(encoding="utf-8").splitlines():
        linia = linia.strip()
        if not linia or linia.startswith("#"):
            continue
        m = CHANNEL_RE.search(linia)
        ids.append(m.group(2) if m else linia)
    return [(i, "", []) for i in ids if i.isdigit()]

# ---------------------------------------------------------------- core


async def przejdz(page, origin, guild, kanal, spa=True):
    path = f"/channels/{guild}/{kanal}"
    if spa:
        try:
            await page.evaluate(JS_NAWIGUJ, path)
            await page.wait_for_function(
                "(p) => location.pathname === p", arg=path, timeout=3000)
            return
        except PWTimeout:
            pass
    await page.goto(origin + path, wait_until="domcontentloaded")


async def zbierz_tematy(page, forum_id, limit, pomin, tylko, maks_przewiniec=300):
    try:
        await page.wait_for_selector("[data-item-id]", timeout=20000)
    except PWTimeout:
        print("!! Nie widze listy postow forum (brak [data-item-id]). "
              "Uzyj --lista plik.txt z linkami do tematow.")
        return []
    tematy = {}  # tid -> (tytul, tagi, ukryte)
    bez_zmian = 0

    def zbierz(wynik):
        for tid, tytul, tagi, ukryte in wynik:
            st = tematy.get(tid)
            if st is None or (tagi and not st[1]):
                tematy[tid] = (tytul or (st[0] if st else ""), tagi, ukryte)

    def policz():
        d = [decyzja_tagi(tg, uk, pomin, tylko)[0] for _, tg, uk in tematy.values()]
        return d.count("tak"), d.count("?"), d.count("nie")

    for _ in range(maks_przewiniec):
        zbierz(await page.evaluate(JS_ZBIERZ_TEMATY, forum_id))
        tak, niepewne, nie = policz()
        print(f"   na liscie {len(tematy)} tematow: pasuje {tak}, do sprawdzenia {niepewne}, "
              f"pominiete po tagach {nie}   ", end="\r")
        if tak >= limit:
            break
        przed = len(tematy)
        przesunieto = await page.evaluate(JS_PRZEWIN_LISTE)
        await page.wait_for_timeout(700)
        zbierz(await page.evaluate(JS_ZBIERZ_TEMATY, forum_id))
        bez_zmian = bez_zmian + 1 if len(tematy) == przed else 0
        if not przesunieto and bez_zmian >= 3:
            break
    print()
    wynik = []
    for tid, (t, tg, uk) in tematy.items():
        dec, powod = decyzja_tagi(tg, uk, pomin, tylko)
        if dec == "nie":
            print(f"   pomijam: {t[:50]}  [{'; '.join(tg)}] - {powod}")
        else:
            wynik.append((tid, t, tg))
    return wynik


async def pobierz_zalaczniki(context, urls, folder: Path, prefix: str):
    pliki = []
    for n, url in enumerate(urls, 1):
        try:
            r = await context.request.get(url, timeout=30000)
            if not r.ok:
                continue
            typ = (r.headers.get("content-type") or "").split("/")[-1].split(";")[0]
            ext = {"jpeg": "jpg"}.get(typ, typ) if typ else "bin"
            plik = folder / f"{prefix}_{n:02d}.{ext}"
            plik.write_bytes(await r.body())
            pliki.append(plik.name)
        except Exception as e:  # noqa: BLE001
            print(f"      (nie pobrano zalacznika: {e})")
    return pliki


async def zrob_temat(page, args, origin, guild, tid, tytul, tagi_karty, nr, out: Path):
    await przejdz(page, origin, guild, tid, spa=not args.bez_spa)
    try:
        # wiadomosci tego watku maja id "chat-messages-<thread_id>-<message_id>"
        await page.wait_for_selector(f'li[id^="chat-messages-{tid}-"]', timeout=args.timeout * 1000)
    except PWTimeout:
        return None, "nie zaladowal sie"
    # zawsze zacznij od gory tematu (Discord moze otworzyc temat nizej, np. na ostatnio czytanej)
    na_gorze = 0
    for _ in range(args.max_przewijania):
        stan = await page.evaluate(JS_DO_GORY, tid)
        if stan["gora"] and stan["start"]:
            break
        # na samej gorze, a pierwszego posta brak (np. usuniety) - nie mecz sie dalej
        na_gorze = na_gorze + 1 if stan["gora"] else 0
        if na_gorze >= 4:
            print("      (na gorze tematu nie ma pierwszego posta - moze zostal usuniety)")
            break
        await page.wait_for_timeout(600)  # czas na doczytanie starszych wiadomosci
    else:
        print("      (nie udalo sie dojsc do pierwszego posta - temat bardzo dlugi?)")
    await page.wait_for_timeout(300)
    await page.evaluate(JS_POKAZ_PIERWSZY, tid)
    await page.wait_for_timeout(700)  # Discord wczytuje zdjecia dopiero gdy post jest na ekranie
    try:
        await page.wait_for_function(JS_OBRAZY_ZALADOWANE, arg=tid, timeout=8000)
    except PWTimeout:
        pass
    await page.wait_for_timeout(int(args.ustabilizuj * 1000))

    info = await page.evaluate(JS_INFO_TEMATU, [tid, args.wszystkie_zdjecia])
    if not info["startowy"] and not args.wszystkie_zdjecia:
        print("      (nie widac zadnej wiadomosci - zdjecia nie zostana pobrane)")
    tytul = tytul or info["tytul"]
    tagi = list(dict.fromkeys(list(tagi_karty) + info["tagi"]))
    dec, powod = decyzja_tagi(tagi, False, args.pomin, args.tylko)
    if dec == "nie":
        return {"thread_id": tid, "tytul": tytul, "tagi": "; ".join(tagi),
                "url": f"{origin}/channels/{guild}/{tid}", "status": f"pominiety: {powod}",
                "czas": time.strftime("%Y-%m-%d %H:%M:%S")}, None
    zdjecia = filtruj_typy(unikalne_zdjecia(info["urls"]), args.pomin_typy, args.tylko_typy)
    plik = out / f"{nr:04d}_{tid}_{slug(tytul)}.png"

    if args.tylko_czat:
        el = await page.query_selector('main[class*="chatContent"], [class*="chatContent"], main')
        if el:
            await el.screenshot(path=str(plik))
        else:
            await page.screenshot(path=str(plik))
    else:
        await page.screenshot(path=str(plik))

    pliki_zal = []
    if zdjecia and not args.bez_zalacznikow:
        zal_dir = out / "zalaczniki"
        zal_dir.mkdir(exist_ok=True)
        pliki_zal = await pobierz_zalaczniki(page.context, zdjecia, zal_dir, f"{nr:04d}_{tid}")

    return {
        "plik": plik.name, "thread_id": tid, "tytul": tytul, "tagi": "; ".join(tagi),
        "url": f"{origin}/channels/{guild}/{tid}", "liczba_zdjec": len(zdjecia),
        "zdjecia_url": " ".join(zdjecia), "zalaczniki_pliki": " ".join(pliki_zal),
        "status": "ok", "czas": time.strftime("%Y-%m-%d %H:%M:%S"),
    }, None


async def znajdz_strone_aplikacji(browser):
    for ctx in browser.contexts:
        for p in ctx.pages:
            if "discord.com" in p.url and "overlay" not in p.url and "splash" not in p.url:
                return p
    return None


async def scrape(args):
    m = CHANNEL_RE.search(args.forum)
    if not m:
        sys.exit("--forum musi byc linkiem typu https://discord.com/channels/SERWER/KANAL")
    guild, forum_id = m.group(1), m.group(2)
    u = urlparse(args.forum)
    origin = f"{u.scheme}://{u.netloc}"

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / "wyniki.csv"
    gotowe, gotowe_ok = wczytaj_gotowe(csv_path)

    async with async_playwright() as pw:
        if args.tryb == "app":
            try:
                browser = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{args.port}")
            except Exception as e:  # noqa: BLE001
                sys.exit(f"Nie moge polaczyc sie z aplikacja Discord na porcie {args.port}: {e}\n"
                         "Uruchom Discord z --remote-debugging-port (patrz README) albo uzyj --tryb browser.")
            page = await znajdz_strone_aplikacji(browser)
            if not page:
                sys.exit("Polaczono, ale nie znaleziono okna Discorda.")
            context = page.context
            start_url = page.url
        else:
            context = await pw.chromium.launch_persistent_context(
                str(PROFIL), headless=args.headless, executable_path=args.chrome,
                viewport={"width": args.szerokosc, "height": args.wysokosc})
            page = context.pages[0] if context.pages else await context.new_page()
            start_url = None
            await page.goto(origin + f"/channels/{guild}/{forum_id}", wait_until="domcontentloaded")

        if args.pomin or args.tylko:
            print(f">> Pomijam tagi: {args.pomin or '-'}   Tylko tagi: {args.tylko or '-'}")
        if args.lista:
            tematy = wczytaj_liste(Path(args.lista))
        else:
            print(f">> Otwieram forum {forum_id} i zbieram tematy...")
            await przejdz(page, origin, guild, forum_id, spa=not args.bez_spa)
            tematy = await zbierz_tematy(page, forum_id, args.limit, args.pomin, args.tylko)
        juz = len(gotowe_ok)
        print(f">> Cel: {args.limit} zrzutow. Kandydatow: {len(tematy)} (juz zrobione wczesniej: {juz})")

        uaktualnij_naglowek(csv_path)
        nowy_plik = not csv_path.exists()
        with csv_path.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=POLA_CSV)
            if nowy_plik:
                w.writeheader()
            ok = bledy = pominiete = 0
            t0 = time.time()
            for nr, (tid, tytul, tagi) in enumerate(tematy, 1):
                if ok + juz >= args.limit:
                    break
                if nr < args.od or tid in gotowe:
                    continue
                wiersz, blad = None, None
                for proba in range(1 + args.powtorzenia):
                    try:
                        wiersz, blad = await asyncio.wait_for(
                            zrob_temat(page, args, origin, guild, tid, tytul, tagi, nr, out),
                            timeout=args.limit_czasu)
                    except asyncio.TimeoutError:
                        wiersz, blad = None, f"temat trwal ponad {args.limit_czasu}s - pomijam"
                    except Exception as e:  # noqa: BLE001
                        wiersz, blad = None, str(e).splitlines()[0]
                    if wiersz:
                        break
                    await page.wait_for_timeout(1500)
                if wiersz and wiersz["status"].startswith("pominiety"):
                    pominiete += 1
                    print(f"          #{nr:<4} POMIN {wiersz['tytul'][:50]}  [{wiersz['tagi']}] - {wiersz['status']}")
                elif wiersz:
                    ok += 1
                    tg = f"  [{wiersz['tagi']}]" if wiersz["tagi"] else ""
                    print(f"[{ok + juz:>3}/{args.limit}] #{nr:<4} OK  zdjec={wiersz['liczba_zdjec']:<2} {wiersz['tytul'][:50]}{tg}")
                else:
                    bledy += 1
                    wiersz = {"thread_id": tid, "tytul": tytul, "status": f"blad: {blad}",
                              "url": f"{origin}/channels/{guild}/{tid}",
                              "czas": time.strftime("%Y-%m-%d %H:%M:%S")}
                    print(f"          #{nr:<4} BLAD {tid}: {blad}")
                w.writerow(wiersz)
                f.flush()
                await asyncio.sleep(args.przerwa + random.uniform(0, args.przerwa))

        print(f">> Koniec: {ok} zrzutow, {pominiete} pominietych po tagach, {bledy} bledow, {time.time() - t0:.0f}s. Wyniki: {csv_path}")

        if args.tryb == "app" and start_url:
            p = urlparse(start_url).path
            if CHANNEL_RE.search(p):
                await page.evaluate(JS_NAWIGUJ, p)
        else:
            await context.close()


async def diagnoza(args):
    """Wypisuje, co skrypt widzi w temacie aktualnie otwartym w Discordzie."""
    import json
    async with async_playwright() as pw:
        if args.tryb == "app":
            browser = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{args.port}")
            page = await znajdz_strone_aplikacji(browser)
            if not page:
                sys.exit("Nie znaleziono okna Discorda.")
        else:
            ctx = await pw.chromium.launch_persistent_context(
                str(PROFIL), headless=False, executable_path=args.chrome,
                viewport={"width": 1400, "height": 900})
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto(args.temat or "https://discord.com/channels/@me")
            print("Otworz temat ze zdjeciem w oknie przegladarki, potem wcisnij Enter tutaj.")
            await asyncio.get_event_loop().run_in_executor(None, input)
        m = CHANNEL_RE.search(page.url)
        if m:
            tid = m.group(2)
            for _ in range(20):
                stan = await page.evaluate(JS_DO_GORY, tid)
                if stan["gora"]:
                    break
                await page.wait_for_timeout(600)
            await page.evaluate(JS_POKAZ_PIERWSZY, tid)
            await page.wait_for_timeout(2000)
        wynik = await page.evaluate(JS_DIAGNOZA)
        tekst = json.dumps(wynik, ensure_ascii=False, indent=2)
        print(tekst)
        Path("diagnoza.txt").write_text(tekst, encoding="utf-8")
        print("\nZapisano tez do diagnoza.txt")


async def login(args):
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            str(PROFIL), headless=False, viewport={"width": 1400, "height": 900})
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto("https://discord.com/login")
        print("Zaloguj sie w otwartym oknie, potem wcisnij Enter tutaj.")
        await asyncio.get_event_loop().run_in_executor(None, input)
        await ctx.close()
        print(f"Sesja zapisana w {PROFIL}")


def main():
    ap = argparse.ArgumentParser(description="Zrzuty ekranu tematow z forum Discorda")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("login", help="(tryb browser) zaloguj sie raz i zapisz sesje")

    s = sub.add_parser("scrape", help="zrob zrzuty tematow")
    s.add_argument("--forum", required=True, help="link do kanalu-forum")
    s.add_argument("--tryb", choices=["app", "browser"], default="app")
    s.add_argument("--port", type=int, default=9222, help="port debugowania aplikacji")
    s.add_argument("--out", default="zrzuty", help="folder wyjsciowy")
    s.add_argument("--limit", type=int, default=150, help="ile zrzutow zrobic (tematy pominiete sie nie licza)")
    s.add_argument("--pomin-tagi", dest="pomin", type=lista_arg, default=[],
                   help='pomijaj tematy z tymi tagami, po przecinku: --pomin-tagi "pytanie,zamkniete"')
    s.add_argument("--tylko-tagi", dest="tylko", type=lista_arg, default=[],
                   help='bierz tylko tematy z ktorymkolwiek z tych tagow: --tylko-tagi "showcase,galeria"')
    s.add_argument("--lista", help="plik z linkami/ID tematow zamiast zbierania z forum")
    s.add_argument("--przerwa", type=float, default=1.0,
                   help="min. przerwa miedzy tematami w s (faktycznie losowo przerwa..2*przerwa)")
    s.add_argument("--ustabilizuj", type=float, default=0.8,
                   help="dodatkowe czekanie po zaladowaniu tematu przed zrzutem")
    s.add_argument("--timeout", type=int, default=15, help="max czekania na temat w s")
    s.add_argument("--od", type=int, default=1,
                   help="zacznij od tematu o tym numerze (numer = poczatek nazwy pliku zrzutu)")
    s.add_argument("--limit-czasu", type=int, default=60,
                   help="max sekund na jeden temat; po tym czasie temat jest pomijany")
    s.add_argument("--max-przewijania", type=int, default=40,
                   help="ile razy max. przewinac w gore, zeby dojsc do pierwszego posta")
    s.add_argument("--powtorzenia", type=int, default=1, help="ile razy ponowic nieudany temat")
    s.add_argument("--tylko-czat", action="store_true", help="zrzut tylko obszaru wiadomosci")
    s.add_argument("--bez-zalacznikow", action="store_true", help="nie pobieraj zdjec z tematow")
    s.add_argument("--pomin-typy", type=lista_arg, default=[],
                   help='nie licz i nie pobieraj plikow tych typow, np. --pomin-typy "gif,webp"')
    s.add_argument("--tylko-typy", type=lista_arg, default=[],
                   help='licz i pobieraj tylko pliki tych typow, np. --tylko-typy "jpg,png"')
    s.add_argument("--wszystkie-zdjecia", action="store_true",
                   help="licz i pobieraj zdjecia z calego tematu, nie tylko z pierwszego posta")
    s.add_argument("--bez-spa", action="store_true", help="przeladowuj strone zamiast szybkiej nawigacji")
    s.add_argument("--headless", action="store_true", help="(browser) bez okna")
    s.add_argument("--chrome", help="(browser) sciezka do wlasnej przegladarki Chrome/Chromium")
    s.add_argument("--szerokosc", type=int, default=1400)
    s.add_argument("--wysokosc", type=int, default=900)

    d = sub.add_parser("diagnoza", help="pokaz co skrypt widzi w otwartym temacie (gdy zdjec=0)")
    d.add_argument("--tryb", choices=["app", "browser"], default="app")
    d.add_argument("--port", type=int, default=9222)
    d.add_argument("--chrome")
    d.add_argument("--temat", help="(browser) link do tematu")

    args = ap.parse_args()
    akcja = {"login": login, "scrape": scrape, "diagnoza": diagnoza}[args.cmd]
    asyncio.run(akcja(args))


if __name__ == "__main__":
    main()
