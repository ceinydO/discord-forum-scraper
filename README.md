# Discord forum scraper

Otwiera po kolei tematy z forum na Discordzie, robi zrzut ekranu każdego,
zapisuje go do folderu i pobiera zdjęcia z tematu. Potem filtr odsiewa
nieudane tematy według reguł z `filtr_config.json`.

> ⚠️ **Uwaga:** automatyzowanie konta użytkownika jest niezgodne z regulaminem
> Discorda i może skończyć się blokadą konta. Używasz na własne ryzyko.
> Zostaw domyślne przerwy między tematami i nie uruchamiaj narzędzia masowo.

## Instalacja (raz)

```
pip install -r requirements.txt
playwright install chromium      # potrzebne tylko w trybie przeglądarki
```

## 1. Zrzuty – przez aplikację Discord (`--tryb app`)

1. Uruchom Discorda z portem debugowania:
   - **Windows:** kliknij dwukrotnie `start_discord_debug.bat`
   - **Mac:** zamknij Discorda (Cmd+Q), potem w Terminalu:
     `open -a Discord --args --remote-debugging-port=9222`
2. Sprawdź, czy działa: otwórz w przeglądarce http://127.0.0.1:9222/json.
   Powinna się pokazać lista z adresem `discord.com/...`.
3. W Discordzie kliknij forum prawym przyciskiem → **Kopiuj link**
   (jeśli brak opcji: Ustawienia → Zaawansowane → Tryb dewelopera).
4. Uruchom:
   ```
   python scraper.py scrape --forum "https://discord.com/channels/SERWER/FORUM" --limit 150
   ```
   Każdy temat jest przewijany na samą górę, do pierwszego posta.
   Tematy z tagami podanymi w `--pomin-tagi` są pomijane już na liście forum.
   Jeśli tag jest ukryty na karcie pod „+2”, temat zostaje otwarty i pominięty bez zrzutu.
   Okno Discorda będzie samo przełączać tematy – nie klikaj w nie w tym czasie.
   Po zakończeniu wraca do kanału, na którym byłeś.

Jeśli aplikacja nie pozwoli się podłączyć, użyj trybu przeglądarki:
```
python scraper.py login                       # raz: zaloguj się w oknie, potem Enter
python scraper.py scrape --forum "..." --tryb browser --limit 150
```

### Co powstaje w `zrzuty/`
- `0001_<id>_<tytul>.png` – zrzut tematu
- `zalaczniki/` – zdjęcia z pierwszego posta każdego tematu, w pełnej rozdzielczości
- `wyniki.csv` – tytuł, tagi, link, liczba zdjęć, status każdego tematu

Przerwane? Uruchom ponownie to samo polecenie – gotowe tematy są pomijane.

### Przydatne opcje
| opcja | co robi |
|---|---|
| `--limit 150` | ile zrzutów zrobić (pominięte tematy się nie liczą) |
| `--pomin-tagi "pytanie,zamknięte"` | od razu pomijaj tematy z tymi tagami (nie są otwierane) |
| `--tylko-tagi "showcase,galeria"` | bierz tylko tematy z którymkolwiek z tych tagów |
| `--od 37` | zacznij od tematu #37 (numer widać w oknie i na początku nazwy pliku) |
| `--limit-czasu 60` | max sekund na jeden temat, potem przechodzi do następnego |
| `--pomin-typy "gif,webp"` | nie licz i nie pobieraj zdjęć tych typów (temat z samym gifem ma wtedy `zdjec=0`) |
| `--tylko-typy "jpg,png"` | licz i pobieraj tylko zdjęcia tych typów |
| `--wszystkie-zdjecia` | pobieraj zdjęcia z całego tematu (domyślnie tylko z pierwszego posta) |
| `--max-przewijania 40` | ile razy max. przewinąć w górę do pierwszego posta |
| `--przerwa 1.0` | przerwa między tematami (losowo 1–2 s) |
| `--ustabilizuj 0.8` | dodatkowe czekanie przed zrzutem (zwiększ, jeśli zdjęcia nie zdążą się wczytać) |
| `--tylko-czat` | zrzut samego obszaru wiadomości, bez list kanałów |
| `--lista tematy.txt` | zamiast zbierać z forum – weź linki z pliku (1 na linię) |
| `--bez-zalacznikow` | nie pobieraj zdjęć |
| `--bez-spa` | przeładowuj stronę przy każdym temacie (wolniej, ale pewniej) |

## 2. Filtrowanie

```
python filtr.py tagi     zrzuty          # wszystkie tagi z forum i ile tematów je ma
python filtr.py analiza  zrzuty          # tabela parametrów każdego tematu i zdjęcia
python filtr.py filtruj  zrzuty --proba  # pokaż co zostałoby odrzucone, nic nie ruszaj
python filtr.py filtruj  zrzuty          # przenieś odrzucone do zrzuty/odrzucone/
python filtr.py przywroc zrzuty          # cofnij
```

Nic nie jest usuwane – odrzucone trafiają do `zrzuty/odrzucone/`, a powód
do `zrzuty/raport_filtra.csv`. Po zmianie `filtr_config.json` po prostu
uruchom `filtruj` jeszcze raz – wszystko jest oceniane od nowa.

### Reguły (`filtr_config.json`, `null` = wyłączone)

**temat**
- `min_zdjec` – np. `1` odrzuca tematy bez zdjęcia
- `slowa_zakazane_w_tytule` / `slowa_wymagane_w_tytule`
- `tagi_wymagane_jeden_z` – temat zostaje, jeśli ma **co najmniej jeden** z tych tagów
- `tagi_wymagane_wszystkie` – temat musi mieć **każdy** z tych tagów
- `tagi_zakazane` – temat z którymkolwiek z tych tagów odpada

Tagi porównywane są bez wielkości liter i wystarczy fragment nazwy
(`"pomoc"` pasuje do `"🆘 Pomoc"`). Nazwy tagów najprościej skopiować
z wyniku `python filtr.py tagi zrzuty`. Przykład:
```json
"tagi_wymagane_jeden_z": ["showcase", "galeria"],
"tagi_zakazane": ["pytanie", "zamknięte"]
```

**zdjecia** (zdjęcia wrzucone w temacie)
- `min_szerokosc`, `min_wysokosc` – minimalna rozdzielczość w px
- `min_proporcje`, `max_proporcje` – szerokość/wysokość (np. 1.0 = kwadrat, >1 poziome)
- `min_jasnosc`, `max_jasnosc` – 0 (czarne) … 255 (białe)
- `min_kontrast` – niskie = jednolite/puste zdjęcie
- `max_dominujacy_kolor` – udział jednego koloru (0.9 = 90% obrazu jednym kolorem)
- `min_szczegolowosc` – niskie = rozmyte/puste
- `min_dobrych_zdjec` – ile zdjęć musi przejść reguły, żeby temat został
  (`null` = każde złe zdjęcie odrzuca temat)
- `odrzuc_duplikaty` – odrzuca temat z tym samym zdjęciem co wcześniejszy

**zrzut** – te same parametry dla samego zrzutu ekranu (łapie puste,
niezaładowane ekrany).

## Gdy przy tematach pokazuje się `zdjec=0`, choć zdjęcia są

Otwórz w Discordzie taki temat ze zdjęciem (Discord uruchomiony jak w kroku 1) i wpisz:
```
python scraper.py diagnoza
```
Wynik zapisze się też do `diagnoza.txt` – prześlij go, żeby można było poprawić wykrywanie.

## Licencja

MIT – zobacz plik [LICENSE](LICENSE).
