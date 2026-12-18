# Viele Verhaltensweisen können das Krebsrisiko erhöhen – aber wie stark eigentlich?

**Anna Weber, NZZ** · 09.12.2026

Dass Rauchen Lungenkrebs auslösen kann, ist heutzutage jedem bewusst. Aber wie ist es mit der Ernährung? Wie krebsauslösend ist Alkohol wirklich? Wie stark trägt Übergewicht zum Krebsrisiko bei? Und machen Würstchen einen Unterschied? Das verrät der interaktive Rechner der NZZ.

## Rohdaten

- **Relative Risiken nach Krebsart und Risikofaktor.** Die Angaben sind entweder kategorisch (z. B. aktuell, früher oder nie geraucht) oder kontinuierlich (z. B. pro 10 g/Tag oder pro 5 kg/m² BMI).

  *Datengrundlage:* «Cancer cases attributable to modifiable lifestyle risk factors in Switzerland between 2015 and 2019» von Jiang et al.

- **Häufigkeit der Risikofaktoren in der Schweizer Bevölkerung.** Für Rauchen und körperliche Inaktivität werden die jeweiligen Bevölkerungsanteile verwendet. Für den BMI und den Verzehr von Lebensmitteln gehen geschlechtsspezifische Durchschnittswerte in die Rechnung ein.

  *Datengrundlage:* menuCH (2014/15) und Swiss Health Survey (2007).

- **Lebenszeitrisiken nach Krebsart.** Die Zahlen geben das durchschnittliche Lebenszeitrisiko in der Bevölkerung an.

  *Datengrundlage:* NICER-Studie «Age-dependent risk and lifetime risk of developing cancer in Switzerland» von Six et al. (Daten von 2009–2013).

## Definitionen

$$
\begin{array}{ll}
\textbf{Bezeichnung} & \textbf{Symbol} \\ \hline
\text{Risikofaktor} & f \\
\text{Geschlecht} & s \\
\text{Krebsart} & c \\
\text{Lebenszeitrisiko der Bevölkerung} & L_{s,c} \\
\text{Ausgangsrisiko bei Nie-Rauchen und körperlicher Aktivität} & U_{s,c} \\
\text{Bevölkerungsanteil einer Expositionsgruppe} & p \\
\text{Relatives Risiko einer Gruppe} & R \\
\text{Relatives Risiko pro Schrittweite} & R_{\mathrm{Schritt}} \\
\text{Multiplikator für die persönliche Angabe} & R_{f,s,c} \\
\text{Geschätztes Lebenszeitrisiko für das Profil} & E_{s,c} \\
\text{Schrittweite der Exposition} & r_f \\
\text{Wert der persönlichen Antwort} & x_f \\
\text{Durchschnittswert für das jeweilige Geschlecht} & \bar{x}_{f,s}
\end{array}
$$

## Berechnungen

Das Schweizer Lebenszeitrisiko umfasst Menschen mit unterschiedlichem Rauchverhalten und unterschiedlicher körperlicher Aktivität. Für jede Krebsart und jedes Geschlecht wird daraus das Ausgangsrisiko einer Person geschätzt, die nie geraucht hat und körperlich aktiv ist. Dazu werden zwei Korrekturfaktoren berechnet.

Beim **Rauchen** gehen drei Gruppen ein. Jede Gruppe erhält ein Gewicht entsprechend ihrem Bevölkerungsanteil. In der Formel steht *p* für diesen Anteil und *R* für das relative Risiko der jeweiligen Gruppe. Wer nie geraucht hat, gehört zur Referenzgruppe mit einem relativen Risiko von 1. 

$$
K_{\mathrm{Rauchen}}
= p_{\mathrm{nie}}
+ p_{\mathrm{ehemals}} R_{\mathrm{ehemals}}
+ p_{\mathrm{aktuell}} R_{\mathrm{aktuell}}
$$

Bei der **körperlichen Aktivität** gibt es zwei Gruppen. Körperlich Aktive bilden die Referenzgruppe. Für körperlich Inaktive geht das relative Risiko der Inaktivität ein.

$$
K_{\mathrm{Bewegung}}
= (1-p_{\mathrm{inaktiv}})
+ p_{\mathrm{inaktiv}} R_{\mathrm{inaktiv}}
$$

Für das Ausgangsrisiko teilen wir das durchschnittliche Lebenszeitrisiko durch beide Korrekturfaktoren. Die Bevölkerungsanteile gehen als Zahlen zwischen 0 und 1 ein, beispielsweise 0,2 für 20 Prozent.

$$
U_{s,c} = \frac{L_{s,c}}{K_{\mathrm{Rauchen}} \cdot K_{\mathrm{Bewegung}}}
$$

Beim Rauchen und bei der Bewegung bestimmt die gewählte Antwort direkt den Risikomultiplikator. Wer nie geraucht hat und körperlich aktiv ist, erhält für beide Faktoren einen Multiplikator von 1.

Bei BMI und Ernährung steht jede Antwortkategorie für **einen festen Zahlenwert**.

| Antwort im Fragebogen | Wert in der Berechnung |
| --- | --- |
| Verarbeitetes Fleisch · «1–5 Portionen pro Woche» | 150 Gramm pro Woche (drei Portionen à 50 Gramm oder rund 21 Gramm am Tag) |
| BMI · «Übergewicht (BMI 25–30)» | BMI von 28 |

Entscheidend ist dann, wie weit dieser Wert vom Durchschnitt für das jeweilige Geschlecht entfernt liegt. Dazu teilen wir die Differenz durch die Schrittweite, für die das relative Risiko angegeben ist, etwa 50 Gramm verarbeitetes Fleisch pro Tag oder 5 BMI-Einheiten. Das relative Risiko pro Schritt wird mit der so berechneten Anzahl Schritte potenziert. Beim Durchschnitt ist die Differenz null und der Multiplikator beträgt 1.

$$
R_{f,s,c} = R_{\mathrm{Schritt}}^{(x_f-\bar{x}_{f,s})/r_f}
$$

### Geschätztes Lebenszeitrisiko

Das geschätzte absolute Lebenszeitrisiko für eine Krebsart ergibt sich, indem man das Ausgangsrisiko mit den Multiplikatoren aller berücksichtigten Antworten multipliziert.

$$
E_{s,c} = U_{s,c} \cdot \prod_f R_{f,s,c}
$$

## Einschränkungen

**Relative und absolute Risiken.** Das Modell beschreibt Unterschiede mit relativen Risiken. Wie gross der Unterschied in Prozentpunkten ausfällt, hängt vom Ausgangsrisiko ab. Ein relatives Risiko von 1,2 entspricht bei einem Ausgangsrisiko von 5 Prozent einem Anstieg auf 6 Prozent, also um einen Prozentpunkt.

**Individuelles Grundrisiko.** Für Menschen desselben Geschlechts beginnt die Berechnung bei einer gegebenen Krebsart mit demselben Ausgangsrisiko. Das ignoriert, dass jeder Mensch z. B. aufgrund genetischer Faktoren ein anderes Grundrisiko für Krebs mitbringen kann. Diese unterschiedlichen Grundrisiken führen auch zu individuell unterschiedlichen Anstiegen im absoluten Risiko bei Risikoverhalten.

**Zusammenspiel der Faktoren.** Die Berechnung setzt voraus, dass sich die relativen Risiken miteinander multiplizieren lassen. Zudem treten manche Verhaltensweisen häufig gemeinsam auf. Wer wenig Früchte isst, hat wohl eine höhere Wahrscheinlichkeit, auch wenig Gemüse zu essen. Wer sich wenig bewegt, ist mit höherer Wahrscheinlichkeit übergewichtig. Die Effekte sind also in der Realität weniger streng voneinander getrennt, als die Berechnung annimmt.

**Zeithorizont.** Das Ergebnis ist eine Modellschätzung des Lebenszeitrisikos für die jeweilige Krebsart. Das aktuelle Alter geht nicht in die Berechnung ein. Das verbleibende Risiko ab dem heutigen Alter lässt sich daraus nicht ablesen.
