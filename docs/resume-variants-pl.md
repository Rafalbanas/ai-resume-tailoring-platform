# CV: dobór treści i dwa warianty PDF

Domyślnym układem nowych dokumentów jest Modern Sidebar. ATS Friendly nadal
używa identyfikatora `ats_classic` w API i historii. W podglądzie zapisanego
CV przycisk **Both PDFs** tworzy ZIP z dwóch renderów tej samej wersji,
bez kolejnego wywołania modelu, zmiany szablonu w historii ani ponownego
doboru faktów. Jeżeli podsumowanie wymaga zatwierdzenia, najpierw sprawdź
przytoczone źródła. ATS nie zawiera zdjęcia. Liczba stron może się różnić.

## Dane i odpowiedzi

Pole `projects[].context` w profilu jest opcjonalne: `personal`, `academic`,
`training`, `professional` lub pusty ciąg. Brak wartości nie oznacza pracy
komercyjnej. Wypełniaj je tylko na podstawie potwierdzonych informacji.
Przy zmianie profilu trzeba ponownie sprawdzić podsumowania związane ze
starszą wersją danych. Nowe fakty nie aktualizują automatycznie zapisanych CV.

Pytania w analizie dotyczą brakujących lub częściowych wymagań oraz skali
pracy i rezultatów projektów. Przy pytaniach przypisanych do konkretnej
firmy lub projektu wpisz kompletne zdanie, które może trafić do CV.
Serwer ustala właściciela na podstawie pytania, nie pola z nazwą firmy
przesłanego z przeglądarki. Zapis wymaga zgody. Odpowiedź o teorii lub
nauce nie nadaje uprawnień do dodawania dowolnego poziomu w Skills Bank.

Edycja zapisanego dokumentu nie wymaga LLM. **Section visibility** pozwala
ukrywać i przywracać sekcje bez kasowania treści. Zachowano tryby ręczne
Truth Lock: wyłączenie kontroli nie jest potwierdzeniem danych w profilu.

## Ograniczenia AI

Widoczne w dostępnej treści deklaracje PL/EN są rozpoznawane heurystycznie.
W trybie interaktywnym sprawdź zasady przed analizą; jeśli wykluczają AI,
wybierz samodzielny import tekstu i edycję ręczną, bez funkcji AI.
Przetwarzanie wsadowe pomija takie oferty (`manual_required`).
Brak ostrzeżenia nie oznacza zgody pracodawcy, zwłaszcza gdy formularz jest
na osobnej stronie, za logowaniem albo wczytywany dopiero po interakcji.

## Powtarzalna kontrola lokalna

Z katalogu repozytorium, z zainstalowanymi zależnościami oraz Poppler:

```sh
.venv/bin/python -m scripts.verify_resume_variants /ścieżka/do/nowego-katalogu --data data
```

Skrypt używa dziesięciu syntetycznych ofert i profilu z podanego katalogu.
Nie wysyła danych do dostawcy modeli. Odtwarza ścieżkę od pustego szkicu
przez walidację, dopasowanie i renderowanie. Nie jest testem jakości
odpowiedzi konkretnego modelu. Pliki PDF, DOCX, HTML i obrazy stron zawierają
dane osobowe; trzymaj je poza repozytorium. Przejrzyj obrazy i porównaj
kolejność odczytu z `pdftotext`. Kontrola `pypdf` w eksporcie sprawdza
kolejność głównej kolumny, nie gwarantuje działania każdego parsera ATS.
