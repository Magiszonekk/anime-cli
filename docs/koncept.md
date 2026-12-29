# anime-cli: koncept

Oglądanie anime z terminala: wyszukiwanie, odtwarzanie w mpv, powrót do przerwanego
odcinka i śledzenie postępu w MyAnimeList (MAL). Komendy i pełnoekranowe TUI korzystają
z tego samego rdzenia.

Stan: decyzje D1–D5 zatwierdzone 2026-12-26, D6–D8 2026-12-28. Etapy 1–3, okładki (0.4.0) i źródło jako
dodatek (0.5.0) są wydane, D8 zaplanowane. Zostało pierwsze logowanie na prawdziwe konto MAL.

## Decyzje

### D1. Własny moduł źródła wideo

Źródło to wymienny moduł, opisany kontraktem w `src/anime_cli/providers/base.py`. Od 0.5.0 jest osobną
paczką (D7). Pierwsze źródło: Miruro. W próbie z 2026-12-26 cztery z pięciu pierwszych wyników dla
„frieren” miały od razu ID z MAL, więc tytułów zwykle nie trzeba dopasowywać po nazwie.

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

### D4. Listy sezonowe z oficjalnego API MAL

`anime season` pokazuje, co wychodzi w tym sezonie, a `anime season previous` i
`anime season next` sezon poprzedni i następny. Wybór tytułu prowadzi do odtwarzania.

API MAL ma gotową listę sezonu i nie wymaga do niej logowania, wystarczy Client ID. Zwraca
te same ID, po których rozpoznajemy tytuły w historii.

Najpierw idą nowości, potem serie trwające od wcześniejszych sezonów, jedne i drugie od
najpopularniejszych. Pomijamy teledyski, zwiastuny i reklamy. MAL domyślnie ukrywa część zwykłych serii
(np. „Ranma ½”), więc prosimy go o pełną listę. Są w niej też tytuły dla dorosłych. MAL oznacza je tak
samo jak część zwykłych serii, więc odróżniają je dopiero tagi (D8).

Odrzucone:

- AniList: w próbie z 2026-12-26 działał bez klucza i podawał termin następnego odcinka,
  ale regulamin zabrania używania jego API w innych listach i trackerach anime,
- Jikan (nieoficjalne API MAL): w tej samej próbie nie dało się z nim połączyć.

### D5. Każdy podaje własny Client ID

Umowa API MAL zabrania udostępniania Client ID innym osobom, więc nie może on leżeć w
publicznym repo ani w paczce. Program pyta o niego przy pierwszym użyciu i zapisuje go w
katalogu konfiguracji użytkownika.

Ta sama umowa (punkt 4(f)) wymaga polityki prywatności i zgody na nią przed instalacją albo
logowaniem. Polityka jest w `PRIVACY.md`, a link do niej w README przy instalacji oraz w programie przy
Client ID i logowaniu. Zmienia się razem z tym, co program zapisuje albo wysyła.

### D6. Okładki przez protokół kitty, w innych terminalach bloki

Terminal dostaje obraz raz, pod numerem. Miejsce wskazują zwykłe znaki w kolorze tego numeru
(„Unicode placeholders” z protokołu graficznego kitty). Dla Textuala to tekst, więc przewijanie i okna na
wierzchu działają same. W próbie z 2026-12-28 działało to w kitty 0.51 i Ghostty 1.4. Pozostałe terminale
dostają kolorowe bloki. Obraz skaluje Pillow, które jest w oficjalnym repozytorium Archa.

Adres okładki przychodzi z API MAL razem z tytułem. Pokazujemy ją w całości i nie zapisujemy na dysku.
Pobieranie nie wysyła Client ID ani logowania.

Odrzucone:

- biblioteka textual-image: jest tylko w AUR,
- sixel i obraz umieszczany współrzędnymi (foot, WezTerm, Konsole): Textual nie wie o takim obrazie, więc
  program musiałby sam go czyścić przy przewijaniu i pod oknami.

### D7. Źródło wideo jako osobny dodatek

W anime-cli są interfejs, historia, odtwarzanie i MAL, bez żadnej strony z wideo. Moduł Miruro jest w
osobnym projekcie, który ma anime-cli w zależnościach, więc jedna komenda instaluje całość.
Gdy źródło trzeba wymienić albo usunąć, reszta programu zostaje bez zmian.

Dodatek zgłasza swoją klasę jako entry point w grupie `anime_cli.providers`. Program bierze to źródło,
które jest zainstalowane, a z kilku pierwsze po nazwie. Dodatek korzysta z `anime_cli.providers`,
`anime_cli.models` i `anime_cli.threads`, więc po zmianie w nich trzeba sprawdzić także jego.

Bez źródła działa wszystko, co go nie potrzebuje: sezony, listy, opisy, okładki, historia i konto MAL.
Tam, gdzie trzeba wideo, program mówi, że źródła nie ma, i nie proponuje ponownej próby. Tak samo jest,
gdy dodatek się nie wczytuje, tylko że wtedy podaje powód. `anime --version` podaje wersje obu paczek, bo
każda ma swoją.

Dodatek wskazuje anime-cli adresem repo, bo w PyPI pod tą nazwą jest inny projekt. Komendę `anime`
zgłasza też on, bo pipx udostępnia tylko komendy instalowanego pakietu. W próbie z 2026-12-29 (pipx 1.22
na Archu i 1.4.3 na Ubuntu):

- jedna komenda instaluje obie części, a `pipx reinstall anime-cli-miruro` obie aktualizuje,
- obok zainstalowanego anime-cli 0.4.0 komenda `anime` dalej uruchamia stare, dlatego przejście zaczyna
  się od `pipx uninstall anime-cli`.

Odrzucone:

- trzeci program jako instalator, bo dodatek sam dociąga anime-cli,
- `pipx inject anime-cli` z adresem dodatku: na Archu kończy się konfliktem zależności.

### D8. Szukanie po tagach w katalogu MAL zapisanym na dysku (zaplanowane)

API MAL nie szuka po samym tagu, ale podaje tagi przy każdym tytule. Program pobierze więc listę
wszystkich tytułów, od najpopularniejszych, i przefiltruje ją sam. W próbie z 2026-12-28 były to 63
zapytania, 37 s i 6 MB na dysku, ok. 25 500 tytułów bez teledysków i reklam. Szukanie trwało najwyżej 24 ms.

Katalog pobiera się w tle przy pierwszym użyciu tagów i odświeża najwyżej raz w tygodniu, żeby nie
obciążać MAL. Tytuły dla dorosłych (tagi Hentai i Erotica) widać, a przełącznik w ustawieniach je ukrywa,
także w sezonach.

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

- Po obejrzeniu odcinka wysyłamy jego numer. Zmieniamy tylko licznik i status: „watching”, a
  po ostatnim odcinku „completed”.
- Bez internetu aktualizacja czeka w bazie historii i idzie przy następnym uruchomieniu.
- Licznik w MAL nigdy sam się nie cofa, także przy ponownym oglądaniu. Ponownego oglądania nie
  włączamy sami, a gdy użytkownik włączy je w MAL, przesuwamy tylko licznik.
- Działa to też w drugą stronę: gdy lista w MAL jest dalej i zmieniła się później niż historia,
  `anime continue` idzie od niej. Menu i odcinek, który się włącza, wynikają z tych samych danych.
- Późniejsza decyzja na MAL zostaje. Zaległy odcinek nie zmienia tytułu, który użytkownik po
  obejrzeniu porzucił, wstrzymał, przeniósł do planowanych albo zaczął oglądać od nowa. Tytuł usunięty
  z listy albo z ręcznie obniżonym licznikiem nadal go dostaje.
- Postęp jednego konta nie idzie na listę drugiego. Przy logowaniu zapisujemy nazwę konta i moment, w
  którym ostatnio się zmieniła (`mal-account.json`). Starsze odcinki zostają tylko w historii. To, co
  obejrzano przed pierwszym logowaniem, trafia na listę.
- Kłopoty z MAL nie przerywają oglądania, program tylko o nich mówi. Przed odcinkiem czeka na MAL
  najwyżej 4 s, a po błędzie przez minutę nie pyta drugi raz.
- Program sprawdza zapisane logowanie przed każdym zapytaniem, więc zauważa wylogowanie i zmianę konta
  w drugim terminalu. Tego, co przeczytał z jednego konta, nigdy nie zapisuje na drugim.
- Logowanie: OAuth 2.0 z PKCE (MAL obsługuje tylko metodę `plain`), powrót na
  `http://localhost:8765/callback`. Gdy przeglądarka jest na innym komputerze, adres powrotu
  można wkleić w terminalu.
- Tokeny leżą w katalogu danych użytkownika z prawami 600, nigdy w repo. Odświeżamy je raz na
  dobę używania, więc logowanie wygasa dopiero po miesiącu przerwy. Na odpowiedź, która jest już w
  drodze, wyjście z programu czeka do 5 s, bo stary token może już nie działać.
- `anime new` sprawdza w źródle wideo serie ze statusem „watching”, które są emitowane albo
  skończyły się w ostatnich 30 dniach. MAL nie podaje, ile odcinków już wyszło.

## Komendy

| Komenda | Działanie | Etap |
| --- | --- | --- |
| `anime search <tytuł>` | znajdź, wybierz odcinek, oglądaj | 1 |
| `anime continue` | wróć do przerwanego odcinka albo włącz następny | 1 |
| `anime history` | ostatnio oglądane | 1 |
| `anime login`, `anime logout` | połącz i odłącz konto MAL | 2 |
| `anime list` | niedokończone, a z `planned`, `completed` albo `dropped` inna lista z MAL | 2 |
| `anime new` | nowe odcinki oglądanych serii | 2 |
| `anime sync` | wyślij do MAL zaległy postęp | 2 |
| `anime season` | sezon obecny, z `previous` poprzedni, z `next` następny | 2 |
| `anime` | TUI | 3 |

## Etapy

1. **Odtwarzanie i historia.** Gotowe, gdy na czystym Archu da się wyszukać tytuł,
   odtworzyć odcinek w mpv, przerwać go i wrócić w to samo miejsce, a niedziałający
   strumień sam ustępuje kolejnemu.
2. **MAL i listy.**
3. **TUI.** Projekt ekranów: [tui.md](tui.md).
4. **Dodatki i paczka AUR.** Okładki i źródło jako dodatek (gotowe), szukanie po tagach (D8), pomijanie
   openingów, pobieranie, rekomendacje.

## Stan implementacji

### Etap 1 (2026-12-26)

Sprawdzone na prawdziwej stronie, w kontenerze z Archem (mpv 0.42, FFmpeg 9.1):

- obraz rusza około 1,6 s po wyborze odcinka,
- odcinek przerwany w 10:04 wraca w to samo miejsce, a po jego końcu rusza następny,
- grają wszystkie rodzaje strumieni, które strona dała dla „Frieren”, także z osobną ścieżką
  dźwięku i z dubbingiem,
- polskie napisy włączają się po ustawieniu `slang=pl,en` („Delicious in Dungeon”).

Przejście na następny strumień sprawdzone tylko na lokalnym serwerze, który udaje awarie:
błąd 404, brak odpowiedzi i urwanie w trakcie.

Niesprawdzone: cały odcinek obejrzany bez przerw, obraz i dźwięk na zwykłym pulpicie,
systemy inne niż Arch.

Znane ograniczenia:

- Polskie napisy ma tylko część tytułów.
- Niektóre tytuły nie mają jednoznacznego ID z MAL (np. „JoJo: Stone Ocean Part 2”). Ich
  postęp zostaje tylko lokalnie, a `anime sync` mówi, których to dotyczy.
- Gdy strona nie podaje, ile odcinków ma dubbing, `--dub` uznaje, że go nie ma, choć czasem
  jest („Detective Conan”).
- Moduł czyta dane, które strona wysyła przeglądarce. Jeśli strona zacznie je blokować dla
  innych programów, źródło przestanie działać.

### Etap 2 (2026-12-26)

Sprawdzone na czystym Archu, po instalacji według README:

- na prawdziwym MAL: listy trzech sezonów, odtworzenie tytułu z takiej listy i odrzucenie złego
  Client ID,
- na podstawionym koncie MAL, z prawdziwym źródłem wideo: logowanie, wysyłanie postępu, kolejka
  przy niedziałającym MAL, `anime new`, `anime list` i `anime continue` po odcinkach obejrzanych
  gdzie indziej.

Niesprawdzone: logowanie prawdziwym kontem i zapis na prawdziwej liście. Do tego potrzebne jest
konto właściciela.

### Etap 3 (2026-12-28)

Przed wydaniem kod przeszedł niezależny przegląd, a program próbę z samym README w ręku. Znalezione
błędy są poprawione i mają testy.

Sprawdzone w kontenerach z Archem (mpv 0.42) i Ubuntu 24.04 (mpv 0.37), z prawdziwą stroną wideo,
prawdziwymi sezonami i opisami z MAL i podstawionym kontem:

- program startuje w 0,5 s, wyszukiwanie trwa 0,2 s, a obraz rusza po 1,5–2,2 s,
- naraz działa najwyżej jeden odtwarzacz, także przy szybkiej zmianie odcinków, a po wyjściu żaden,
- skok za koniec odcinka, na pauzie i w trakcie grania, niczego nie zalicza,
- zamknięte okno terminala zapisuje dokładną pozycję, także na pauzie,
- gdy konto zmienia się w drugim terminalu, każde dostaje tylko swoje odcinki,
- bez połączenia z MAL widać lokalną historię i powód,
- aktualizacja z 0.2.0 zachowuje historię, logowanie i odcinek, który czekał na wysłanie.

Niesprawdzone: prawdziwe konto MAL, obraz i dźwięk na zwykłym pulpicie, inne systemy.

Znane ograniczenia:

- Kto był zalogowany w 0.2.0, temu pierwsza zmiana konta nie odetnie jeszcze postępu poprzedniego.
  Zmiana nazwy konta w MAL liczy się jak inne konto.
- To, co było później, obejrzenie czy zmiana na MAL, rozstrzyga zegar komputera. Gdy się spóźnia,
  odcinek porzuconej albo wstrzymanej serii może nie pójść na listę.
- `anime new` czeka na milczący MAL do 30 s, gdy akurat trzeba odnowić logowanie. Pełny dysk w trakcie
  odnowienia kosztuje ponowne logowanie.
- Gdy serwer wideo padnie, a mpv gra jeszcze z bufora, dokładny skok za koniec może zaliczyć odcinek.
  Plik MP4 nie odmawia takiego skoku, więc odcinek się kończy i liczy.
- Odcinek 1080p otwiera okno większe niż mniejszy ekran.

### Okładki (2026-12-28)

Sprawdzone w kitty 0.51 na wirtualnym ekranie, z prawdziwymi okładkami i odcinkiem, a z okładkami z plików
także w Ghostty 1.4, tmuxie i Zelliju:

- okładka jest cała i przy właściwym tytule, także w trakcie odcinka i po szybkim przewijaniu listy,
- pobiera się w 60–230 ms i rysuje w najwyżej 50 ms, poza wątkiem interfejsu,
- najdłuższe zacięcie przy 3000 tytułów to 0,15–0,18 s, podobnie jak bez okładek,
- po zmianie okładki, zamknięciu ekranu i wyjściu z programu terminal nie trzyma już obrazu,
- aktualizacja z 0.3.0 zachowuje historię, logowanie i odcinek, który czekał na wysłanie.

Niesprawdzone: prawdziwy ekran, a także WezTerm, Konsole i foot, które dostają bloki.

Znane ograniczenia:

- Pod oknem na wierzchu prawdziwy obraz znika do jego zamknięcia, bo przyciemnienie zmienia kolor znaków.
- Do terminala idzie ok. 250 KB na okładkę, a przy bardzo dużych literach ok. 770 KB. Przez wolne ssh może
  to być widać.
- Interfejsu nie da się wstrzymać klawiszem ctrl+z, Textual go nie obsługuje.

### Źródło jako dodatek (2026-12-29)

Sprawdzone na Archu i Ubuntu 24.04 z prawdziwą stroną i podstawionym kontem. pipx brał oba repo z lokalnych
kopii:

- jedna komenda instaluje obie paczki i odcinek się odtwarza,
- przejście z 0.4.0 zachowuje historię, logowanie i odcinek, który czekał na wysłanie, a powrót do 0.4.0
  historię,
- dodatek działa też z anime-cli 0.4.0, więc może być opublikowany pierwszy,
- bez dodatku działają sezony, opisy, okładki, listy, historia i konto, a przy wideo program raz mówi, że
  źródła nie ma,
- odtwarzacz, historia, synchronizacja i logowanie są te same co w 0.4.0.

Znane ograniczenia:

- Kto zaktualizuje 0.4.0 komendą z tamtego README (`pipx reinstall anime-cli`), zostanie bez źródła.
  Komunikat prowadzi do sekcji README o dodatkach.
- W kontenerze z Archem (mpv 0.42) napisy przyszły 17 z 42 razy dopiero ok. 5 s po obrazie, na Ubuntu
  (mpv 0.37) ani razu na 10. Gdy wideo rusza, część zapytań DNS zostaje bez odpowiedzi, a system ponawia je
  po 5 s. Nie wiadomo, czy tak jest też poza serwerem, na którym były próby.

## Dziennik decyzji

- 2026-12-26: zatwierdzone D1 (własny moduł źródła), D2 (Python + Textual), D3 (MIT, kod
  pisany niezależnie).
- 2026-12-26: właściciel chce list sezonowych, przeniesione z etapu 4 do 2.
- 2026-12-26: zatwierdzone D5 (każdy podaje własny Client ID), a razem z nim D4 (listy
  sezonowe z API MAL).
- 2026-12-26: start etapu 3. Układ TUI w `tui.md` to propozycja, do oceny na działającej
  wersji.
- 2026-12-27: po przeglądzie przyjęte, właściciel poinformowany: późniejsza decyzja na MAL zostaje, a
  niewysłany postęp nie przechodzi na inne konto.
- 2026-12-28: właściciel wypróbował TUI i zgodził się na publikację 0.3.0. Po jego uwagach zakładki mają
  numery, a `anime --help` zaczyna się od samego `anime`. Okładki wchodzą do następnej wersji, najpierw
  dla kitty.
- 2026-12-28: zatwierdzone D7 (źródło jako dodatek) i D8 (tagi), w tej kolejności, po okładkach. Tytułów
  dla dorosłych właściciel nie chce domyślnie ukrywać.
- 2026-12-28: właściciel zgodził się na publikację 0.4.0.
- 2026-12-29: właściciel zlecił publikację 0.5.0 i dodatku.
