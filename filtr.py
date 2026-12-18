#!/usr/bin/env python3
"""
Filtr zrzutow. Czyta zrzuty/wyniki.csv i reguly z filtr_config.json.
Tematy, ktore nie przejda, sa PRZENOSZONE (nie usuwane) do zrzuty/odrzucone/,
a powod trafia do zrzuty/raport_filtra.csv.

  python filtr.py tagi     zrzuty            # lista wszystkich tagow i ile tematow je ma
  python filtr.py analiza  zrzuty            # pokaz parametry kazdego tematu (do ustawienia progow)
  python filtr.py filtruj  zrzuty --proba    # pokaz co by odrzucil, nic nie ruszaj
  python filtr.py filtruj  zrzuty            # wykonaj
  python filtr.py przywroc zrzuty            # cofnij (przenies wszystko z odrzucone/ z powrotem)
"""
import argparse
import csv
import json
import shutil
import sys
from pathlib import Path

import numpy as np
from PIL import Image

DOMYSLNA_KONFIG = Path(__file__).parent / "filtr_config.json"


# ---------------------------------------------------------------- metryki obrazow

def metryki(path: Path) -> dict:
    """Proste parametry obrazu przydatne do odsiewania pustych/zepsutych grafik."""
    with Image.open(path) as im:
        w, h = im.size
        szary = np.asarray(im.convert("L").resize((min(w, 400), max(1, int(h * min(w, 400) / w)))),
                           dtype=np.float32)
        rgb = np.asarray(im.convert("RGB").resize((128, 128)), dtype=np.uint8)
    kw = (rgb // 16).reshape(-1, 3)  # kwantyzacja kolorow
    _, licz = np.unique(kw, axis=0, return_counts=True)
    gx = np.abs(np.diff(szary, axis=1)).mean() if szary.shape[1] > 1 else 0
    gy = np.abs(np.diff(szary, axis=0)).mean() if szary.shape[0] > 1 else 0
    return {
        "szerokosc": w,
        "wysokosc": h,
        "proporcje": round(w / h, 3),
        "kb": round(path.stat().st_size / 1024, 1),
        "jasnosc": round(float(szary.mean()), 1),
        "kontrast": round(float(szary.std()), 1),
        "dominujacy_kolor": round(float(licz.max() / licz.sum()), 3),
        "szczegolowosc": round(float(gx + gy), 2),
    }


def dhash(path: Path, rozmiar: int = 8) -> int:
    with Image.open(path) as im:
        a = np.asarray(im.convert("L").resize((rozmiar + 1, rozmiar)), dtype=np.int16)
    bity = (a[:, 1:] > a[:, :-1]).flatten()
    return int("".join("1" if b else "0" for b in bity), 2)


def odleglosc(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


# ---------------------------------------------------------------- reguly

def sprawdz_zakres(nazwa, wartosc, reguly, prefix):
    """reguly: {"min_x": .., "max_x": ..} -> lista powodow odrzucenia."""
    powody = []
    mn, mx = reguly.get(f"min_{nazwa}"), reguly.get(f"max_{nazwa}")
    if mn is not None and wartosc < mn:
        powody.append(f"{prefix}{nazwa}={wartosc} < {mn}")
    if mx is not None and wartosc > mx:
        powody.append(f"{prefix}{nazwa}={wartosc} > {mx}")
    return powody


def ocen_obraz(m: dict, reguly: dict, prefix: str):
    powody = []
    for k in ("szerokosc", "wysokosc", "proporcje", "kb", "jasnosc",
              "kontrast", "dominujacy_kolor", "szczegolowosc"):
        powody += sprawdz_zakres(k, m[k], reguly, prefix)
    return powody


def lokalizuj(folder: Path, rel: str) -> Path:
    """Plik w folderze glownym albo (po wczesniejszym filtrowaniu) w odrzucone/."""
    p = folder / rel
    return p if p.exists() else folder / "odrzucone" / rel


def ocen_temat(wiersz: dict, folder: Path, kfg: dict, hashe_zal: list):
    powody = []

    if not wiersz.get("status", "").startswith("ok"):
        return [f"nieudany zrzut ({wiersz.get('status')})"]

    zrzut = lokalizuj(folder, wiersz["plik"])
    if not zrzut.exists():
        return ["brak pliku zrzutu"]

    # --- temat
    t = kfg.get("temat", {})
    liczba = int(wiersz.get("liczba_zdjec") or 0)
    powody += sprawdz_zakres("zdjec", liczba, t, "")
    tytul = (wiersz.get("tytul") or "").lower()
    for s in t.get("slowa_zakazane_w_tytule", []):
        if s.lower() in tytul:
            powody.append(f"tytul zawiera '{s}'")
    wymagane = t.get("slowa_wymagane_w_tytule", [])
    if wymagane and not any(s.lower() in tytul for s in wymagane):
        powody.append("tytul bez wymaganych slow")

    # --- tagi forum (porownanie bez wielkosci liter; fragment nazwy wystarczy)
    tagi = [x.strip().lower() for x in (wiersz.get("tagi") or "").split(";") if x.strip()]
    pasuje = lambda wzor: any(wzor.lower() in tg for tg in tagi)  # noqa: E731
    zakazane = [x for x in t.get("tagi_zakazane", []) if pasuje(x)]
    if zakazane:
        powody.append("zakazany tag: " + ", ".join(zakazane))
    jeden_z = t.get("tagi_wymagane_jeden_z", [])
    if jeden_z and not any(pasuje(x) for x in jeden_z):
        powody.append(f"brak ktoregokolwiek z tagow {jeden_z} (ma: {tagi or 'brak tagow'})")
    for x in t.get("tagi_wymagane_wszystkie", []):
        if not pasuje(x):
            powody.append(f"brak tagu '{x}'")

    # --- zrzut ekranu
    powody += ocen_obraz(metryki(zrzut), kfg.get("zrzut", {}), "zrzut.")

    # --- zalaczone zdjecia
    z = kfg.get("zdjecia", {})
    pliki = [lokalizuj(folder, f"zalaczniki/{p}") for p in (wiersz.get("zalaczniki_pliki") or "").split() if p]
    # min_dobrych_zdjec ustawione -> temat zostaje, jesli ma tyle dobrych zdjec (zle sa ignorowane)
    # min_dobrych_zdjec = null     -> kazde zle zdjecie odrzuca temat
    min_dobrych = z.get("min_dobrych_zdjec")
    zle_zdj, dobre = [], 0
    for p in pliki:
        if not p.exists():
            continue
        try:
            pw = ocen_obraz(metryki(p), z, "")
        except Exception:  # noqa: BLE001 - uszkodzony plik
            pw = ["nie da sie otworzyc"]
        if not pw and z.get("odrzuc_duplikaty"):
            h = dhash(p)
            if any(odleglosc(h, x) <= z.get("prog_duplikatu", 5) for x in hashe_zal):
                pw = ["duplikat zdjecia z innego tematu"]
            else:
                hashe_zal.append(h)
        if pw:
            zle_zdj.append(f"zdjecie {p.name}: " + "; ".join(pw))
        else:
            dobre += 1
    if min_dobrych is None:
        powody += zle_zdj
    elif liczba > 0 and dobre < min_dobrych:
        powody.append(f"dobrych zdjec {dobre} < {min_dobrych}")
        powody += zle_zdj

    return powody


# ---------------------------------------------------------------- komendy

def wczytaj_wiersze(folder: Path):
    p = folder / "wyniki.csv"
    if not p.exists():
        sys.exit(f"Brak {p} - najpierw uruchom scraper.")
    with p.open(encoding="utf-8") as f:
        wiersze = list(csv.DictReader(f))
    # przy wznawianiu ten sam temat moze byc kilka razy - zostaw ostatni wpis
    ost = {}
    for w in wiersze:
        ost[w["thread_id"]] = w
    return list(ost.values())


def analiza(folder: Path):
    kol = ["kb", "jasnosc", "kontrast", "dominujacy_kolor", "szczegolowosc"]
    print(f"{'plik':48} {'zdj':>3} " + " ".join(f"{k[:10]:>10}" for k in kol))
    for w in wczytaj_wiersze(folder):
        p = lokalizuj(folder, w.get("plik") or "-")
        if not w.get("plik") or not p.exists():
            print(f"{w['thread_id']:48} {'-':>3}  ({w.get('status')})")
            continue
        m = metryki(p)
        print(f"{w['plik'][:48]:48} {w.get('liczba_zdjec', ''):>3} " + " ".join(f"{m[k]:>10}" for k in kol))
        if w.get("tagi"):
            print(f"   tagi: {w['tagi']}")
        for z in (w.get("zalaczniki_pliki") or "").split():
            zp = lokalizuj(folder, f"zalaczniki/{z}")
            if zp.exists():
                try:
                    mz = metryki(zp)
                    print(f"   └ {z[:43]:43} {mz['szerokosc']}x{mz['wysokosc']} "
                          + " ".join(f"{mz[k]:>10}" for k in kol))
                except Exception:  # noqa: BLE001
                    print(f"   └ {z[:43]:43} (uszkodzony)")


def lista_tagow(folder: Path):
    from collections import Counter
    wiersze = wczytaj_wiersze(folder)
    licz = Counter(t.strip() for w in wiersze for t in (w.get("tagi") or "").split(";") if t.strip())
    bez = sum(1 for w in wiersze if not (w.get("tagi") or "").strip())
    print(f"Tematow: {len(wiersze)}, bez tagow: {bez}\n")
    for tag, n in licz.most_common():
        print(f"{n:>5}  {tag}")


def przenies(folder: Path, w: dict, cel: Path):
    pliki = []
    if w.get("plik"):
        pliki.append(folder / w["plik"])
    pliki += [folder / "zalaczniki" / z for z in (w.get("zalaczniki_pliki") or "").split()]
    for p in pliki:
        if p.exists():
            dst = cel / p.relative_to(folder)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(dst))


def filtruj(folder: Path, kfg_path: Path, proba: bool):
    kfg = json.loads(kfg_path.read_text(encoding="utf-8"))
    if not proba:
        przywroc(folder, cicho=True)  # kazde filtrowanie ocenia wszystko od nowa
    odrz_dir = folder / "odrzucone"
    hashe = []
    raport, ok, zle = [], 0, 0
    for w in wczytaj_wiersze(folder):
        powody = ocen_temat(w, folder, kfg, hashe)
        if powody:
            zle += 1
            print(f"ODRZUC  {w.get('plik') or w['thread_id']}\n        -> " + "\n        -> ".join(powody))
            if not proba:
                przenies(folder, w, odrz_dir)
        else:
            ok += 1
        raport.append({"thread_id": w["thread_id"], "plik": w.get("plik", ""), "tytul": w.get("tytul", ""),
                       "wynik": "odrzucony" if powody else "zostaje", "powody": " | ".join(powody)})
    if not proba:
        with (folder / "raport_filtra.csv").open("w", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, fieldnames=list(raport[0].keys()) if raport else ["thread_id"])
            wr.writeheader()
            wr.writerows(raport)
    print(f"\nZostaje: {ok}   Odrzucone: {zle}" + ("   (TRYB PROBY - nic nie przeniesiono)" if proba else
                                                     f"   -> {odrz_dir}"))


def przywroc(folder: Path, cicho: bool = False):
    odrz = folder / "odrzucone"
    if not odrz.exists():
        if not cicho:
            print("Nic do przywrocenia.")
        return
    n = 0
    for p in odrz.rglob("*"):
        if p.is_file():
            dst = folder / p.relative_to(odrz)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(dst))
            n += 1
    shutil.rmtree(odrz, ignore_errors=True)
    if not cicho:
        print(f"Przywrocono {n} plikow.")


def main():
    ap = argparse.ArgumentParser(description="Filtr zrzutow z Discorda")
    ap.add_argument("komenda", choices=["analiza", "tagi", "filtruj", "przywroc"])
    ap.add_argument("folder", nargs="?", default="zrzuty")
    ap.add_argument("--config", default=str(DOMYSLNA_KONFIG))
    ap.add_argument("--proba", action="store_true", help="tylko pokaz, nic nie przenos")
    a = ap.parse_args()
    folder = Path(a.folder)
    if a.komenda == "analiza":
        analiza(folder)
    elif a.komenda == "tagi":
        lista_tagow(folder)
    elif a.komenda == "filtruj":
        filtruj(folder, Path(a.config), a.proba)
    else:
        przywroc(folder)


if __name__ == "__main__":
    main()
