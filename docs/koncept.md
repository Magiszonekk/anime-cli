# anime-cli: koncept

Oglądanie anime z terminala: wyszukiwanie, odtwarzanie w mpv, powrót do przerwanego
odcinka i śledzenie postępu w MyAnimeList (MAL). Komendy i pełnoekranowe TUI korzystają
z tego samego rdzenia.

Stan: decyzje D1–D3 zatwierdzone 2026-12-26, trwa etap 1.

## Decyzje

### D1. Własny moduł źródła wideo

Źródło to wymienny moduł w `src/anime_cli/providers/`, opisany kontraktem w
`providers/base.py`. Pierwsze źródło: Miruro. W próbie z 2026-12-26 cztery z pięciu
pierwszych wyników dla „frieren” miały od razu ID z MAL, więc tytułów zwykle nie trzeba
dopasowywać po nazwie.

Koszt: gdy strona się zmieni, naprawiamy moduł sami. Dlatego moduł musi odróżniać „brak
wyników” od „strona wygląda inaczej niż zwykle” i mówić o tym wprost.

Odrzucone:

- wywoływanie ani-cli pod spodem: to interaktywny skrypt, parsowanie jego wyjścia byłoby
  kruche,
- biblioteka anipy-api: w próbie z 2026-12-26 nie znalazła „frieren” w żadnym źródle.

### D2. Python + Textual

Mniej kodu na TUI z kilkoma listami niż w Go. Bierzemy tylko zależności dostępne w
oficjalnych repozytoriach Archa, żeby paczka AUR nie wymagała kolejnych paczek z AUR.

### D3. Licencja MIT, kod pisany niezależnie

ani-cli i curd są na GPL-3.0, więc nie kopiujemy ani nie tłumaczymy ich kodu. Moduły w
`providers/` powstają wyłącznie na podstawie odpowiedzi samej strony. Kto czytał obsługę
źródła w tamtych projektach, nie pisze jej tutaj.

## Dane

Historia leży lokalnie w SQLite.

- Tytuł rozpoznajemy po ID z MAL, a gdy go brak, po ID z AniList. ID ze strony źródła
  trzymamy osobno, bo traci ważność przy zmianie źródła, a historia ma to przetrwać.
- Dla każdego odcinka zapisujemy pozycję, długość i to, czy jest obejrzany.
- Odcinek jest obejrzany po 85% długości.

„Niedokończone” to dwie różne rzeczy:

- przerwany odcinek (pozycję zna tylko lokalna baza),
- seria, w której zostały odcinki do obejrzenia.

## Synchronizacja z MAL (etap 2)

- Po obejrzeniu odcinka wysyłamy jego numer.
- Bez internetu aktualizacja czeka w kolejce i idzie przy następnym uruchomieniu.
- Licznik w MAL nigdy sam się nie cofa, także przy ponownym oglądaniu.
- Logowanie: OAuth 2.0 z PKCE (MAL obsługuje tylko metodę `plain`), powrót na
  `http://localhost:8765/callback`.
- Tokeny leżą w katalogu danych użytkownika z prawami 600, nigdy w repo.

Do rozstrzygnięcia przed etapem 2: czy paczka ma wbudowany Client ID, czy każdy podaje
własny.

## Komendy

| Komenda | Działanie | Etap |
| --- | --- | --- |
| `anime search <tytuł>` | znajdź, wybierz odcinek, oglądaj | 1 |
| `anime continue` | wróć do przerwanego odcinka albo włącz następny | 1 |
| `anime history` | ostatnio oglądane | 1 |
| `anime login` | połącz konto MAL | 2 |
| `anime list unfinished` | niedokończone serie i odcinki | 2 |
| `anime new` | nowe odcinki oglądanych serii | 2 |
| `anime sync` | wymiana postępu z MAL | 2 |
| `anime` | TUI | 3 |

## Etapy

1. **Odtwarzanie i historia.** Gotowe, gdy na czystym Archu da się wyszukać tytuł,
   odtworzyć odcinek w mpv, przerwać go i wrócić w to samo miejsce, a niedziałający
   strumień sam ustępuje kolejnemu.
2. **MAL i listy.**
3. **TUI.**
4. **Dodatki i paczka AUR.** Pomijanie openingów, pobieranie, sezonówki, rekomendacje.

## Dziennik decyzji

- 2026-12-26: zatwierdzone D1 (własny moduł źródła), D2 (Python + Textual), D3 (MIT, kod
  pisany niezależnie).
