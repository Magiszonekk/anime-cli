# TUI: projekt

Stan: gotowe w 0.3.0 (2026-12-28), właściciel wypróbował układ i klawisze. Okładki doszły w 0.4.0.

`anime` bez komendy otwiera pełnoekranowy interfejs. Robi to samo co komendy i korzysta z tego
samego rdzenia. Dochodzą: opis tytułu obok listy, przełączanie list jednym klawiszem i
przeglądanie w trakcie odtwarzania. Teksty w programie są po angielsku, tak jak w komendach.

## Ekran główny

```
 1 Unfinished   2 New   3 Season   4 Lists   5 Search                         tester
 ━━━━━━━━━━━━────────────────────────────────────────────────────────────────────────
   Frieren: Beyond Journey's End        12 of 28     12:34 │ One Piece
 ▌ One Piece                                1178   watched │ TV, 1999, score 8.72
   Steel Ball Run                              1   watched │ Action, Adventure, Fantasy
                                                           │
                                                           │ Barely surviving in a barrel
                                                           │ after passing through a...
 ▶ Frieren, episode 12   12:34 / 24:00   ━━━━━━━━━━━╸───────────
 enter Open   / Filter   p Play   r Refresh   a Account   ? Keys
```

| Zakładka | Zawartość | Wymaga |
| --- | --- | --- |
| Unfinished | niedokończone serie i odcinki, z historii i z listy w MAL | niczego |
| New | nowe odcinki oglądanych serii | konta MAL i źródła wideo |
| Season | sezon, na start obecny | Client ID |
| Lists | Planned, Completed i Dropped | konta MAL |
| Search | wyszukiwarka źródła wideo | źródła wideo |

- Program startuje na „Unfinished”. Najpierw widać lokalną historię, po chwili dochodzi lista z
  MAL.
- Przed nazwą zakładki stoi jej klawisz, a na końcach wiersza z sezonami i listami strzałki. Mają
  główny kolor motywu. Gdy fokus ma pole, tracą go, bo cyfra zostałaby wpisana.
- `enter` otwiera ekran tytułu, a `p` od razu włącza następny odcinek.
- Tytuł przed premierą ma na liście datę premiery. Też można go otworzyć, żeby przeczytać opis.
- „Season” i „Lists” mają pod zakładkami drugi wiersz: sąsiednie sezony albo trzy listy. Zmienia
  się je strzałkami `←` i `→`.
- „New” ładuje się przy pierwszym otwarciu. Obejrzany odcinek znika z niej sam, tak samo seria,
  która na liście w MAL nie ma już statusu „watching”.
- „Season” ma jedną krótką kolumnę o czasie: „airing”, dzień premiery („Jan 10”) albo rok serii,
  która trwa od wcześniejszego sezonu. Inaczej w 80 kolumnach zostawałaby połowa tytułu.
- „Season” pilnuje daty: gdy zaczyna się nowy sezon, to on jest obecnym. Sezon wybrany strzałkami
  zostaje.
- „Search” ma nad wynikami pole. `enter` szuka i przechodzi do wyników. `esc` na wynikach wraca do
  pola, a w polu do poprzedniej zakładki.
- Dopóki nie ma wyników, fokus ma pole. Inaczej to, co ktoś pisze, działałoby jak klawisze, a `q`
  zamykałoby program.
- Tytuł, który właśnie gra, ma na liście słowo „playing”.

```
 1 Unfinished   2 New   3 Season   4 Lists   5 Search                         tester
 ───────────────────────━━━━━━━━─────────────────────────────────────────────────────
 ←   Summer 2026   [ Fall 2026 ]   Winter 2027   →
 ▌ The Apothecary Diaries Season 3          TV   12 ep.            8.40
   Blue Box Season 2                        TV   12 ep.   airing   8.29
```

## Ekran tytułu

```
 Frieren: Beyond Journey's End                                    watching, 5 of 28
 TV, 2023, 28 ep., score 9.27
 ───────────────────────────────────────────────────────────────────────────────────
    1  The Journey's End                       watched │ Adventure, Drama, Fantasy
    2  It Didn't Have to Be Magic...           watched │
 ▌  3  Killing Magic                             12:34 │ During their decade-long quest
    4  The Land Where Souls Rest                       │ to defeat the Demon King, the
    5  Phantoms of the Dead                            │ members of the hero's party...
 enter Play   / Filter   d Dub   i Info   esc Back
```

- Kursor stoi na odcinku, który włączyłoby `anime continue`.
- Po obejrzeniu odcinka kursor przechodzi na następny, a `enter` go włącza.
- `d` przełącza między japońskim dźwiękiem z napisami a angielskim dubbingiem. Kursor zostaje na
  odcinku, także wtedy, gdy dubbing go nie ma i trzeba do niego wrócić.
- W wąskim oknie opis nie mieści się obok odcinków. Wtedy `i` pokazuje go zamiast nich.
- Tytuł bez odcinków, na przykład przed premierą, od razu pokazuje opis i datę premiery.
- Bez źródła wideo jest tak samo: opis z okładką zajmuje całe okno, a nad nim stoi powód.

## Okładki

```
│ ▄▄▄▄▄▄▄▄▄▄▄▄▄▄  Frieren: Beyond
│ ██████████████  Journey's End
│ ██████████████  TV, 2023, 28 ep.,
│ ██████████████  score 9.24
│ ██████████████  Adventure, Drama
│ ▀▀▀▀▀▀▀▀▀▀▀▀▀▀  Studio: Madhouse
│
│ During their decade-long quest to
│ defeat the Demon King, the members...
```

Okładka jest wszędzie tam, gdzie opis tytułu: obok list od 110 kolumn, na ekranie tytułu, a w wąskim
oknie pod `i`. Stoi po lewej od nazwy i faktów, a opis jest pod nimi i przewija się razem z nią.

- Miejsce na okładkę ma proporcje 5:7. Zajmuje najwyżej połowę wysokości okna, 20 wierszy i połowę
  szerokości opisu, żeby obok zmieściły się nazwa i fakty. Obraz mieści się w nim cały, bez
  przycinania i zniekształceń.
- Miejsce jest zajęte od razu, więc tekst nie skacze, gdy obraz przyjdzie. Gdy tytuł nie ma okładki albo
  nie da się jej wczytać, tekst zajmuje całą szerokość. Komunikatu nie ma, to tylko ozdoba.
- Obraz pobiera się tak jak opis, gdy kursor postoi na tytule 0,3 s. Do tego czasu miejsce jest puste.
  Okładki innego tytułu nie widać tam nigdy.
- kitty i Ghostty pokazują prawdziwy obraz, pozostałe terminale kolorowe bloki, dwa piksele na znak.
  tmux i Zellij nie przepuszczają obrazów, więc w nich też są bloki, nawet w kitty.
- Okno na wierzchu przyciemnia ekran pod sobą. Prawdziwy obraz wtedy znika, bo jego numer to kolor
  znaków, i wraca po zamknięciu okna.
- Okładki zostają tylko w pamięci, ostatnie 60. Kończąc, program każe terminalowi zapomnieć obrazy.

## Odtwarzanie

- mpv ma swoje okno, a na dole każdego ekranu jest pasek z postępem.
- Naraz gra jeden odcinek. Włączenie innego zamyka poprzedni i zapisuje jego pozycję.
- `x` zamyka odtwarzacz. Wyjście z programu też go zamyka i zapisuje pozycję, a zamknięte okno
  terminala działa jak `q`.
- `p` na tytule, który gra, niczego nie przerywa i nie zmienia dźwięku. Po 85% odcinka włącza
  następny, a gdy go nie ma, mówi o tym i odcinek gra dalej.
- Pozycja zapisuje się co 5 s, a w czasie pauzy od razu, także po skoku. Miejsce, do którego mpv
  dopiero przewija, się nie liczy: strumień może odmówić, a mpv podaje wtedy przez chwilę koniec
  odcinka.
- Po obejrzanym odcinku lista z MAL ładuje się jeszcze raz, więc liczby na ekranach są aktualne.

## Konto MAL

Okno pod `a` prowadzi przez Client ID i logowanie, a zalogowanemu pozwala się wylogować. Po
zalogowaniu listy odświeżają się same.

Adres logowania jest zawsze widoczny, a `ctrl+y` go kopiuje, bo przeglądarka może być na innym
komputerze. Adres, na którym skończy, można wtedy wkleić w tym samym oknie. Zamknięcie okna
przerywa logowanie. Gdy port logowania zajmuje inny program, okno mówi o tym i zostaje wklejenie
adresu.

Konto można też zmienić komendą w drugim terminalu. Otwarty program sprawdza zapisane logowanie
przed każdym zapytaniem, więc nic nie trafia już na poprzednie konto. Nową listę wczytuje `r` albo
otwarcie okna konta. Odcinek obejrzany po wylogowaniu czeka na komputerze, a po zalogowaniu w drugim
terminalu wysyła go `r`.

## Klawisze

| Klawisz | Działanie |
| --- | --- |
| `1`–`5`, `tab`, `shift+tab` | zmień zakładkę |
| `←`, `→` | poprzedni i następny sezon albo lista |
| strzałki, `j`, `k`, `pgup`, `pgdn`, `home`, `end` | ruch po liście |
| `enter` | otwórz tytuł, włącz odcinek |
| `p` | włącz następny odcinek zaznaczonego tytułu |
| `/` | filtruj listę, `esc` kończy filtrowanie |
| `d` | napisy albo dubbing |
| `i` | opis zamiast odcinków, gdy okno jest wąskie |
| `J`, `K` | przewiń opis |
| `r` | odśwież |
| `x` | zamknij odtwarzacz |
| `a` | konto MAL |
| `ctrl+y` | w oknie konta: skopiuj adres logowania |
| `?` | pokaż wszystkie klawisze |
| `ctrl+p` | paleta: motyw i jakość |
| `esc` | wróć, zakończ filtr, wyjdź z wyszukiwarki |
| `q`, w trakcie pisania `ctrl+q` | wyjdź |

## Zasady

- Sieć i odtwarzacz nigdy nie działają w wątku interfejsu. Wyjście z programu nie czeka na sieć.
- To, co już wiemy, widać od razu. Świeższe dane podmieniają listę, a kursor zostaje na tym
  samym tytule.
- Brak internetu, konta albo Client ID to zwykły stan listy. W jej miejscu jest zdanie, czego
  brakuje i który klawisz to załatwia. Na brak źródła wideo żaden klawisz nie pomoże, więc zamiast niego
  jest adres. Mieści się w całości także w 80 kolumnach, żeby dało się go kliknąć albo skopiować.
- Rdzeń mówi tylko, co jest nie tak. Co z tym zrobić, dopisuje interfejs: komendy podają komendę,
  a TUI klawisz (`backend.explain`).
- W tekstach nie podajemy klawisza, gdy fokus ma pole, bo zostałby w nim wpisany.
- Błędy zostają na ekranie 10 s, inne powiadomienia 5 s. Nie zasłaniają paska odtwarzania.
- Gdy nie da się odczytać historii, widać to, co było ostatnio, i raz komunikat.
- Teksty ze stron wyświetlamy dosłownie, nigdy jako znaczniki Textuala. „[Oshi no Ko]” to
  prawdziwy tytuł.
- Stan tytułu i odcinka mówi słowo albo liczba, kolor tylko pomaga.
- Kolory pochodzą tylko z motywu, więc działa każdy motyw Textuala, także `ansi-dark`, który
  bierze kolory terminala. Domyślny jest `nord`. Wybrany motyw i jakość są zapamiętywane.
- Programu da się używać od 80×24 znaków. Panel z opisem pojawia się od 110 kolumn.
- Stopka mieści się w 80 kolumnach także z włączonym filtrem i w trakcie odcinka. Dlatego nie ma
  w niej palety ani `q`, wymienia je okno pod `?`.
- Opis z MAL pokazujemy bez zmian, bo umowa API zabrania jego edycji. Ładuje się, gdy kursor
  postoi na tytule przez 0,3 s, więc przewijanie listy nie wysyła zapytań.

## Moduły

Wszystkie leżą w `src/anime_cli/tui/`.

| Moduł | Zadanie |
| --- | --- |
| `app.py` | aplikacja: motyw, ustawienia, wspólne klawisze, wyjście |
| `background.py` | praca poza wątkiem interfejsu |
| `backend.py` | wszystko, czego ekrany potrzebują od rdzenia, bez niczego o Textualu |
| `browser.py` | lista z filtrem, szybka także przy ponad tysiącu odcinków |
| `playback.py` | odtwarzanie w tle i pasek z postępem |
| `settings.py` | zapamiętany motyw i jakość |
| `about.py` | opis tytułu, obok listy albo zamiast niej |
| `cover.py` | okładka w opisie: miejsce, wczytywanie, wymiana |
| `pictures.py` | obraz jako znaki terminala, przez protokół kitty albo z bloków |
| `home.py`, `title.py`, `account.py` | ekrany |

Opisy tytułów wspólne z komendami leżą w `src/anime_cli/describe.py`.
