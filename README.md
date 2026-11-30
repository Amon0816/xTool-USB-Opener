# xTool-USB-Opener

Ein Tool, das es ermöglicht, mehrere xTool-Studio-Dateien auf einer gemeinsamen „Leinwand“ zu öffnen.

Diese Software ist für die **Lehrerseite** gedacht. Die Software für die **Schülerseite** findest du im Projekt [xTool USB Saver](https://github.com/Amon0816/xTool-USB-Saver/).

## Warum?

Wir arbeiten in der Schule oft mit mehreren XS-/XCS-Dateien. Alle zusammen auf dem Lehrerrechner auf einer Leinwand zu öffnen, dauert lange – vor allem, wenn eine Lehrkraft neu in diesem Bereich ist.

Um dieses Problem zu lösen, habe ich mit Claude den xTool USB Opener gebaut.

## Wie funktioniert es?

Das Programm liest XCS/XS-Dateien von einem USB-Stick oder aus einem normalen Ordner und packt alles auf eine gemeinsame Leinwand.

Die Originaldateien werden dabei nicht verändert.

Da XCS/XS-Dateien im Grunde auf JSON bzw ZIP basieren, können sie relativ einfach bearbeitet werden. Das Programm verändert also nichts direkt in xTool Studio, sondern arbeitet ausschließlich mit den Projektdateien.

## Unterstützte Cutter

Aktuell stehen folgende Geräte in der Vorauswahl zur Verfügung (können in XS natürlich geändert werden):

- xTool S1
- xTool M1 Ultra

## Material

Standardmäßig ist aktuell folgendes Material eingestellt:

**1/8" (3 mm) Basswood Plywood**

In Zukunft ist ein Auswahlfenster geplant. Die Holzarten können aber auch weiterhin in XS geändert werden.

## Bilder

Hier sind die Importieren datein in xTool Studio

<img src="Media/xTool_Mac.png" alt="xTool USB Opener auf dem Mac" width="500">

Die Programm-Oberfläche vom xTool USB Opener

<img src="Media/GUI_Mac.png" alt="GUI auf dem Mac" width="500">

## Experimentelle Features

Wenn eine Leinwand voll ist, werden die restlichen Dateien automatisch auf einer neuen Leinwand geöffnet.

## Installation

**Python:** [Download](https://www.python.org/downloads/)

**Das Tool selbst:**
Gehe in den [macOS-Ordner dieses Repositorys](https://github.com/Amon0816/xTool-USB-Opener/tree/main/MacOS) (aktuell wird nur macOS unterstützt) und lade dir die `.py`-Datei der neuesten Version herunter. Sollte diese nicht funktionieren, kannst du eine ältere Version ausprobieren.

## Ausführung

**macOS:**

Öffne das Terminal und gib `python3` ein (mit einem Leerzeichen hinter der 3). Ziehe anschließend die heruntergeladene `.py`-Datei per Drag & Drop in das Terminal und drücke Enter. Fertig!

## Achtung

Dieses Projekt steht in keinem Zusammenhang mit der Firma xTool und wird weder von xTool entwickelt noch offiziell unterstützt.
