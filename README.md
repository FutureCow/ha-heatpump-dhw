# Heat Pump DHW — Slimme warmtepomp boiler integratie voor Home Assistant

Intelligente sturing van je warmtepomp boiler (warm tapwater) op basis van zonne-energie, dynamische stroomprijzen en douche-schema's.

## Functies

| Functie | Beschrijving |
|---------|-------------|
| ☀️ Zonne-energie modus | Verwarmt automatisch als er voldoende PV-overschot is |
| 🚀 Boost modus | Verhoogt doeltemperatuur tijdelijk bij groot overschot; activeer optioneel elektrisch element |
| 💶 Dynamische prijsmodus | Verwarmt in de goedkoopste uren/kwartieren (15/30/60 min prijsresolutie, automatisch herkend) |
| 🔢 Niet-aaneengesloten uren | Kies de N goedkoopste losse uren — dure tussenuren worden overgeslagen |
| 🧱 Aaneengesloten blok | Optioneel: verwarmt in het goedkoopste aaneengesloten tijdblok |
| 🚿 Douche schema | Pre-heat zodat er altijd genoeg warm water is op het geplande tijdstip |
| 🦠 Legionella preventie | Wekelijkse run naar 65°C (configureerbaar dag/uur) |
| 🏖️ Vakantie modus | Houdt een minimale temperatuur aan bij afwezigheid |
| 📬 Push notificaties | Melding bij sessie start/einde, legionella run en storingen |
| 📊 Energie tracking | kWh en kosten per sessie, maand en jaar — nauwkeuriger met energiemeter sensor |
| 🧠 Slim leren | Leert opwarmtijd, opstarttijd, verwarmingssnelheid en warmteverlies tank uit metingen |
| ⚡ COP berekening | Berekent en logt de coefficient of performance per sessie |
| 🛡️ Anti-blokkeer | Korte verplichte run als de pomp te lang stilstond |

## Installatie

### Via HACS (aanbevolen)

1. Voeg deze repository toe als aangepaste repository in HACS
2. Installeer "Heat Pump DHW"
3. Herstart Home Assistant
4. Ga naar **Instellingen → Integraties → Voeg toe → Heat Pump DHW**

### Handmatig

1. Kopieer de map `custom_components/heatpump_dhw/` naar je HA `custom_components/` map
2. Kopieer `www/heatpump-dhw-card/` naar je HA `www/` map
3. Herstart Home Assistant

## Verwachte sensor formaten

Hieronder staat per sensor welke eenheid en welk formaat verwacht wordt. Verkeerde eenheden zorgen ervoor dat de sturing niet werkt.

### Hardware sensoren

| Sensor | Eenheid | Formaat | Voorbeeld |
|--------|---------|---------|-----------|
| Boiler watertemperatuur | `°C` | Decimaal getal | `54.3` |
| Vermogen / verbruik | `W` | Geheel of decimaal getal | `850` |
| Energiemeter (optioneel) | `kWh` | Cumulatieve teller | `1234.5` |

> **Energiemeter sensor:** Als je een kWh-meter hebt op je boiler, geef die dan op. De integratie berekent dan het verbruik per sessie nauwkeuriger dan via de vermogenssensor.

### Hardware bediening

| Entiteit | Type | Waardebereik | Voorbeeld |
|----------|------|-------------|-----------|
| Gewenste temperatuur | `number` of `input_number` | `35` – `80` °C | `55` |
| Warmtepomp schakelaar | `switch` of `input_boolean` | `on` / `off` | — |
| E-heater schakelaar (optioneel) | `switch` of `input_boolean` | `on` / `off` | — |
| E-heater setpoint entiteit (optioneel) | `number` of `input_number` | °C | `65` |

> **E-heater setpoint:** Sommige boilers activeren het elektrisch element alleen als een apart setpoint hoger wordt ingesteld dan de warmtepomp-setpoint. Geef in dat geval de bijbehorende entiteit op.

### Zon & dynamische prijzen

| Sensor | Eenheid | Formaat | Voorbeeld | Veelgebruikte integratie |
|--------|---------|---------|-----------|--------------------------|
| PV opwekking | `W` | Geheel getal, **positief** | `2400` | Omvormer / SolarEdge / Growatt |
| PV overschot | `W` | Geheel getal, **positief** = overschot naar net | `1100` | Omvormer / DSMR / P1 |
| Huidige stroomprijs | `€/kWh` | Decimaal getal, **inclusief BTW en belasting** | `0.087` | Zonneplan, Tibber, ENTSO-E |
| Prijsvoorspelling | `€/kWh` | Decimaal getal | `0.065` | Zonneplan, Tibber |

> **Belangrijk voor de prijssensor:** De waarde moet in **€/kWh** zijn, inclusief alle belastingen en BTW. Bij Zonneplan is dit de sensor `sensor.zonneplan_current_electricity_price` (staat al in de juiste eenheid). Bij Tibber gebruik je `sensor.tibber_..._current_price`. Controleer altijd of de eenheid `€/kWh` toont in de HA entiteit — als het `ct/kWh` of een andere eenheid is, werkt de drempelwaarde niet correct.

#### Prijsvoorspelling sensor — ondersteunde formaten

De prijsvoorspelling sensor (`price_forecast_sensor`) wordt gebruikt voor de "goedkoopste X uur" modus. De integratie herkent automatisch welk formaat de sensor gebruikt:

**Zonneplan app** — attribuut `forecast` met `datetime` en `electricity_price` (in miljoensten van een euro):
```json
[{"datetime": "2024-01-15T14:00:00+01:00", "electricity_price": 87500}, ...]
```
Gebruik hiervoor `sensor.zonneplan_current_electricity_tariff`.

**Zonneplan app, per kwartier** — attribuut `forecast` met `start_date` en `price_tax_included.amount` (in tienmiljoensten van een euro). Gebruik `sensor.zonneplan_current_quarter_hourly_electricity_tariff` bij een kwartiercontract, zowel voor de prijsvoorspelling als voor de huidige prijs.

**Zonneplan template** — attributen `prices_today` en `prices_tomorrow` met `time` en `price`:
```json
[{"time": "2024-01-15T14:00:00+01:00", "price": 0.087}, ...]
```

**Nordpool / ENTSO-E** — attributen `raw_today` en `raw_tomorrow` met `start` en `value`:
```json
[{"start": "2024-01-15T14:00:00+01:00", "value": 0.087}, ...]
```

**Tibber** — attributen `prices` of `price_info` met `startsAt` en `total`:
```json
[{"startsAt": "2024-01-15T14:00:00+01:00", "total": 0.087}, ...]
```

**Generieke fallback** — als geen van de bovenstaande formaten herkend wordt, scant de integratie automatisch alle list-attributen op bekende veld-namen (`start`, `time`, `datetime`, `startsAt`, `hour` voor tijd; `price`, `value`, `total`, `amount` voor prijs). Werkt met vrijwel elke energieprijs-sensor.

Als er geen voorspelling beschikbaar is, verwarmt de prijsmodus alleen nog voor de douche-schema's, kort voor het tijdstip.

### Optionele sensoren

| Sensor | Type | Verwachte waarde | Voorbeeld |
|--------|------|-----------------|-----------|
| Weersverwachting | `weather` entiteit | HA standaard weather | `weather.thuis` |
| Buitentemperatuur | `°C` | Decimaal getal | `12.5` |
| Temperatuur opstellingsruimte | `°C` | Decimaal getal; voor het warmteverlies van de tank. Aan te raden als de boiler op zolder of in een schuur staat. Ook achteraf in te stellen via Opties | `21.0` |
| Aanwezigheid | `binary_sensor`, `person`, `device_tracker` of `input_boolean` | `on` / `home` = thuis | `binary_sensor.iemand_thuis` |

> **Aanwezigheid:** De integratie beschouwt de volgende states als "thuis": `on`, `home`, `true`. Alles anders (bijv. `off`, `not_home`) activeert de vakantie modus als die ingeschakeld staat.

---

## Configuratie

De integratie wordt ingesteld via een UI wizard met 5 stappen:

1. **Hardware sensoren** — boiler temperatuur, verbruiksmeter
2. **Hardware bediening** — doeltemperatuur, warmtepomp schakelaar, elektrisch element
3. **Zon & prijzen** — PV overschot sensor, prijsvoorspelling sensor, huidige prijs sensor
4. **Optionele sensoren** — weer, aanwezigheid, notificatie service
5. **Drempelwaarden** — overschot drempel, prijsdrempel, temperaturen

Na installatie zijn alle instellingen aanpasbaar via **Instellingen → Integraties → Heat Pump DHW → Configureren**:
- **Drempelwaarden & temperaturen** — alle drempelwaarden, temperaturen én sensoren (prijsvoorspelling, huidige prijs, energiemeter, temperatuur opstellingsruimte). Een leeggemaakte sensor wordt niet meer gebruikt
- **Douche schema's** — tot 3 douche-momenten met tijd, dagen en temperatuur

## Dashboard card

De integratie bevat een kant-en-klare Lovelace card met:

- 🔥 **Verwarmingsindicator** — pulserende vlam als er actief verwarmd wordt, druppel bij standby
- 🌡️ **Temperatuurbalk** — huidige boilertemperatuur met een gekleurde marker voor de doeltemperatuur
- 📊 **Prijsgrafiek** — de komende 24 uur als gekleurde staven (groen = goedkoop, rood = duur), met markering voor geplande verwarmingsblokken en het volgende verwarmingsmoment
- ⚡ **Sessiestatistieken** — kWh verbruik, kosten en huidig vermogen
- 🔘 **Modusschakelaars** — directe bediening van alle modi

### Installatie

**Stap 1 — JavaScript resource toevoegen**

Via de UI: **Instellingen → Dashboards → Drie-puntjes (⋮) → Resources → Toevoegen**

Of in `configuration.yaml`:
```yaml
lovelace:
  resources:
    - url: /local/heatpump-dhw-card/heatpump-dhw-card.js
      type: module
```

Herstart Home Assistant na het toevoegen.

**Stap 2 — Card toevoegen aan je dashboard**

De namen beginnen met de naam van het apparaat in Home Assistant, standaard "Heat Pump DHW". Heb je het hernoemd, dan zie je op de pagina van het apparaat hoe de entiteiten bij jou heten.

```yaml
type: custom:heatpump-dhw-card
title: Warmtepomp Boiler
temp_sensor: sensor.heat_pump_dhw_boiler_temperatuur
mode_sensor: sensor.heat_pump_dhw_actieve_modus
status_sensor: sensor.heat_pump_dhw_status
power_sensor: sensor.heat_pump_dhw_huidig_vermogen  # optioneel
session_kwh_sensor: sensor.heat_pump_dhw_sessie_energie
session_cost_sensor: sensor.heat_pump_dhw_sessie_kosten
next_heating_sensor: sensor.heat_pump_dhw_volgende_verwarming
price_forecast_sensor: sensor.zonneplan_current_electricity_tariff  # voor prijsgrafiek
target_temp_sensor: number.boiler_setpoint    # optioneel, doeltemperatuur in grafiek
manual_switch: switch.heat_pump_dhw_handmatig_verwarmen  # optioneel, grote knop
solar_switch: switch.heat_pump_dhw_zonne_energie_modus
price_switch: switch.heat_pump_dhw_schema_prijs_modus
boost_switch: switch.heat_pump_dhw_boost_modus
vacation_switch: switch.heat_pump_dhw_op_vakantie
legionella_switch: switch.heat_pump_dhw_legionella_preventie
```

### Configuratie-opties

| Optie | Vereist | Beschrijving |
|-------|---------|-------------|
| `temp_sensor` | ✅ | Boiler watertemperatuur sensor |
| `mode_sensor` | ✅ | Actieve modus sensor (`sensor.heat_pump_dhw_actieve_modus`) |
| `status_sensor` | aanbevolen | Status tekst sensor |
| `power_sensor` | — | Huidig vermogen in W |
| `session_kwh_sensor` | — | kWh verbruik huidige sessie |
| `session_cost_sensor` | — | Kosten huidige sessie |
| `next_heating_sensor` | aanbevolen | Timestamp volgende geplande verwarming |
| `price_forecast_sensor` | — | Prijsvoorspelling sensor (zelfde als in integratie-configuratie) — activeert de prijsgrafiek |
| `target_temp_sensor` | — | Setpoint-entiteit van de boiler; als niet opgegeven wordt de doeltemperatuur uit de statustekst gehaald |
| `manual_switch` | — | Schakelaar handmatig verwarmen, als grote knop |
| `solar_switch` | — | Schakelaar zonne-energiemodus |
| `price_switch` | — | Schakelaar prijsmodus |
| `boost_switch` | — | Schakelaar boost modus |
| `vacation_switch` | — | Schakelaar "Op vakantie" |
| `legionella_switch` | — | Schakelaar legionella preventie |

### Prijsgrafiek

De grafiek toont de komende 24 uur op basis van de `price_forecast_sensor`, of korter als de prijzen nog niet zo ver bekend zijn. De slot-grootte (15/30/60 min) wordt automatisch herkend.

| Element | Betekenis |
|---------|-----------|
| Eerste staaf | Huidig uur/kwartier |
| Groene staaf | Goedkoop uur/kwartier |
| Oranje staaf | Uur/kwartier met een prijs ertussenin |
| Rode staaf | Duur uur/kwartier |
| Lichte achtergrond achter een staaf | Hier plant de integratie de verwarming (alleen met `next_heating_sensor`) |
| Bedragen rechtsboven | Laagste en hoogste prijs in de grafiek |

## Alle instellingen (drempelwaarden & opties)

Alle onderstaande opties zijn instelbaar via **Instellingen → Integraties → Heat Pump DHW → Configureren → Drempelwaarden & temperaturen**.

### Zonne-energie modus

| Instelling | Standaard | Beschrijving |
|-----------|-----------|-------------|
| Zonne-energie modus | aan | Verwarmt automatisch bij voldoende PV-overschot |
| Min. overschot voor zonne-modus (W) | `500` | Minimaal PV-overschot voordat de boiler start |
| Boost modus | aan | Activeert boost (hoger setpoint / e-heater) bij groot overschot |
| Overschot voor boost (W) | `2000` | Overschotdrempel voor boost modus |

> **Niet pendelen:** de warmtepomp verbruikt zelf een deel van het overschot. Met een vermogenssensor telt de integratie dat verbruik erbij op, anders zou een sessie zichzelf meteen uitschakelen. Is er 10 minuten lang te weinig overschot, dan stopt de sessie. Kies een drempel die minstens zo hoog is als het verbruik van de warmtepomp.

### Dynamische prijsmodus

| Instelling | Standaard | Beschrijving |
|-----------|-----------|-------------|
| Dynamische prijs modus | aan | Verwarmt in de goedkoopste uren |
| Maximale prijs (€/kWh) | `0` | Bovengrens: boven deze prijs start de prijsmodus niet, behalve als de douche anders koud wordt (`0` = geen grens) |
| Prijsmodus: goedkoopste aaneengesloten blok | uit | Als aan: verwarmt in het goedkoopste aaneengesloten blok in plaats van losse goedkoopste uren |

> **Slot-resolutie:** De prijsmodus ondersteunt automatisch 15-, 30- en 60-minuut prijsresolutie. De resolutie wordt per forecast automatisch herkend — geen configuratie nodig. Bij slots korter dan een uur telt elke extra start van de warmtepomp mee als kosten, zodat hij niet pendelt voor een fractie van een cent.

### Temperaturen

| Instelling | Standaard | Beschrijving |
|-----------|-----------|-------------|
| Normale doeltemperatuur (°C) | `55` | Dagelijks streefdoel |
| Boost temperatuur (°C) | `65` | Hogere doeltemperatuur tijdens boost modus |
| Vakantie minimumtemperatuur (°C) | `40` | Minimumtemperatuur als vakantie modus actief is |
| Boiler activeringsdrempel (°C onder setpoint) | `0` | Als je boiler pas reageert als de temperatuur minstens X graden onder het setpoint zit, stel dit hier in (bijv. `5`). `0` = uitgeschakeld. |

> **Boiler activeringsdrempel:** Sommige warmtepompen reageren niet op een aan-commando als de boilertemperatuur al dicht bij het setpoint zit (bijv. geen actie als boiler op 47°C staat en setpoint 50°C is). Stel de drempel in op de dode zone van jouw hardware zodat de integratie niet zinloos blijft proberen. De prijsmodus start altijd pas bij minstens 3 °C onder de doeltemperatuur, zodat de pomp niet elk uur kort aanslaat. Is de drempel hoger, dan wacht hij tot die drempel, tenzij het water anders bij de volgende douche te koud zou zijn. De drempel bepaalt alleen of een sessie start: een lopende sessie en de legionella run gaan door tot de doeltemperatuur (min 1 °C).

### Legionella preventie

| Instelling | Standaard | Beschrijving |
|-----------|-----------|-------------|
| Legionella preventie | aan | Wekelijkse run naar hoge temperatuur |
| Legionella temperatuur (°C) | `65` | Doeltemperatuur voor legionella run |
| Dag van legionella run | zondag | Dag van de week |
| Uur van legionella run | `13` | Uur van de dag (0–23) |

> **Doorlooptijd:** de run start op het ingestelde dag/uur, maar stopt pas zodra de doeltemperatuur echt bereikt is — ook als dat langer duurt dan het gestarte uur (bijv. door een trage opwarmsnelheid of een douche tijdens de run). Als de doeltemperatuur na 5 uur nog niet gehaald is, stopt de run met een waarschuwingsmelding in plaats van een "voltooid"-melding, en wordt er pas weer geprobeerd bij de eerstvolgende geplande cyclus.

### Slim leren & energiebeheer

| Instelling | Standaard | Beschrijving |
|-----------|-----------|-------------|
| Warmteverlies tank (°C/u) | `0.5` | Startwaarde voor warmteverlies; wordt automatisch bijgeleerd uit metingen |
| Tankvolume (L) | `200` | Gebruikt voor COP-berekening |
| Anti-blokkeer interval (dagen) | `3` | Maximaal aantal dagen zonder verwarming voordat een verplichte korte run plaatsvindt |
| Voorspellend verwarmen | aan | Slaat prijsmodus over als er de komende dag veel zon verwacht wordt: tot 12:00 telt vandaag, daarna morgen. Werkt alleen met de zonne-energie modus aan (zodat de boiler daarna op zonne-energie wordt verwarmd) |

> **Opstarttijd:** na het aanzetten verwarmt de warmtepomp eerst het koude water onder in de tank, en de tanksensor blijft dan een tijd staan: na een douche vaak bijna een uur. De integratie meet per sessie hoe lang het duurt voordat de sensor 0,3 °C boven de starttemperatuur komt. Sessies met een tapbeurt in die tijd tellen niet mee. De mediaan van de laatste 10 telt mee in de planning, de noodstart en de douchewaarschuwing. Je ziet hem als attribuut `startup_lag_min` van de sensor "Opwarmtijd (gemiddeld)". Zolang er nog niets gemeten is, rekent hij met 0.
>
> Die wachttijd hoort bij koud water onder de sensor. Vlak na een stop is de tank nog doorgeroerd en reageert de sensor binnen enkele minuten. De planning telt daarom pas weer opstarttijd zodra er getapt is, en meet hem ook alleen dan. Tappen herkent hij aan een daling van meer dan 1 °C binnen een half uur, of aan een tank die sinds de stop meer dan 1 °C extra kwijt is boven op het stilstandsverlies. Ook zonder tappen komt na uren stilstand een deel van de wachttijd terug (gemeten: 17 tot 57 minuten). Daar rekent de planning nog niet mee.

> **Warmteverlies:** het stilstandsverlies leert hij alleen van een doorgeroerde tank, dus na een stop waarbij de warmte de sensor bereikte en er sindsdien niets getapt is. Na een douche kruipt het koude water onder de sensor omhoog: de sensor zakt dan uren 0,6–0,7 °C/u, terwijl de tank zelf zo'n 0,2 °C/u verliest. Het meten begint een uur na de stop, want direct na een stop zakt de sensor ongeveer 0,5 °C terwijl het water tot rust komt. Een meting loopt van de ene sensorstap tot de stap 0,5 °C lager, en telt mee als de tank een half uur later nog doorgeroerd is. De sensor "Gemeten warmteverlies tank" toont de laatste 10 metingen samen, bij de normale temperatuur: de totale daling gedeeld door de totale tijd. Zo middelt uit dat een tanksensor niet overal even snel reageert. Bij de Airwell verandert de stand rond 48,5 en 52,5 °C twee keer zo snel als daarbuiten.

> **COP:** de warmte die de tanksensor ziet (stijging plus stilstandsverlies), gedeeld door de stroom in dezelfde minuten. Minuten waarin de sensor de warmte niet kan zien, tellen aan beide kanten niet mee. Dat zijn tapbeurten tijdens het verwarmen en de opstarttijd van elke sessie: tot de sensor 0,3 °C gestegen is, gaat de warmte in het koude water eronder. Blijft die stijging drie uur uit, dan warmt de pomp de tank niet op en telt de stroom vanaf dan wel mee. Het aandeel van die minuten komt van de vermogenssensor, of zonder die sensor van de energiemeter. De sessie-COP verschijnt vanaf 0,3 kWh getelde stroom, de maand- en jaar-COP vanaf 0,5 kWh. Met één tanksensor blijft het een benadering: na een grote tapbeurt staat de tank in lagen, en dan valt de COP van de sessie daarna te hoog uit.

> **Kosten:** de stroom maal de prijs van dat moment. Valt de prijssensor weg, dan telt de laatst bekende prijs, ook na een herstart. Is er geen prijssensor ingesteld, dan worden er geen kosten geboekt.

### Vakantie modus

| Instelling | Standaard | Beschrijving |
|-----------|-----------|-------------|
| Vakantie modus na afwezigheid van (uur) | `24` | Aantal uren dat de aanwezigheidssensor `off`/`not_home` moet zijn voordat vakantie modus automatisch inschakelt |

---

## Douche schema instellen

Ga naar **Instellingen → Integraties → Heat Pump DHW → Configureren** en voeg douche-tijden toe.
Per schema stel je in:
- Tijdstip (bijv. 07:30)
- Dagen van de week
- Vereiste temperatuur

De integratie berekent automatisch wanneer het voorverwarmen moet starten op basis van de geleerde opwarmtijd. Het verwarmen voor een douche is een kwartier van tevoren klaar.

Meer dan 12 uur voor de douche verwarmt hij tot de voorverwarmtemperatuur, daarna tot de douchetemperatuur. Met de prijsmodus aan werken het schema en het bijwarmen op prijs samen:
- Staat het bijwarmen op prijs al gepland, dan slaat hij het voorverwarmen over: dat bijwarmen gaat toch naar de normale temperatuur, in de goedkoopste uren van het komende etmaal.
- Een lopende prijssessie maakt zijn beurt af. Het schema neemt hem niet over, zolang de normale temperatuur genoeg is voor de douche.
- Loopt een schemasessie door als prijssessie, dan telt dat als één sessie: de melding "klaar", de opwarmtijd en de COP gaan over het geheel.

## Vakantie modus

De vakantie modus houdt de boiler op een minimale temperatuur (standaard 40°C) bij afwezigheid. Zakt de tank onder het minimum, dan verwarmt hij tot een paar graden erboven: minstens 4 °C, of de boiler activeringsdrempel als die groter is. Er zijn twee schakelaars:

### Schakelaar 1 — "Vakantie detectie" (`switch.heat_pump_dhw_vakantie_detectie`)
Zet de automatische afwezigheidsdetectie aan of uit. Als een aanwezigheid-sensor is ingesteld en deze geeft langer dan de ingestelde drempel (standaard 24 uur) `off`/`not_home` aan, gaat "Op vakantie" automatisch aan. Als deze schakelaar uit staat, wordt er nooit automatisch vakantie modus geactiveerd.

### Schakelaar 2 — "Op vakantie" (`switch.heat_pump_dhw_op_vakantie`)
De werkelijke vakantie-toestand. Dit is de schakelaar die het verwarmingsgedrag bepaalt.

| Situatie | Gedrag |
|----------|--------|
| Handmatig aan | Vakantie modus actief. Presence sensor negeert deze instelling — alleen handmatig uitzetten stopt de modus. |
| Automatisch aan (via afwezigheidsdetectie) | Gaat automatisch uit zodra je thuiskomt (presence sensor). |
| Handmatig uit | Reset ook de afwezigheidsdetectie direct. |

**Op afstand uitzetten** — zet `switch.heat_pump_dhw_op_vakantie` uit via de HA app onderweg. De boiler valt terug op de normale schema's (douche-schema's, prijsmodus).

**Douche schema's tijdens vakantie** — schema's worden automatisch overgeslagen zolang "Op vakantie" actief is. Na het uitzetten worden schema's weer normaal uitgevoerd.

**Status** — de status-sensor toont `Vakantie — minimum 40°C` zolang vakantie actief is, ook als de boiler al op temperatuur is en niet actief verwarmt.

## Prioriteitsvolgorde

Als meerdere modi tegelijk van toepassing zijn, geldt:

1. Anti-blokkeer run (pompe te lang stil geweest)
2. Legionella preventie (veiligheid, ook tijdens vakantie)
3. Boost modus (groot zonne-overschot)
4. Zonne-energie modus
5. Dynamische prijsmodus
6. Vakantie modus (minimum temperatuur)
7. Douche schema (overgeslagen tijdens vakantie)
8. Standby

## Vereiste entiteiten (minimaal)

- Boiler watertemperatuur sensor
- Warmtepomp aan/uit schakelaar
- Gewenste temperatuur instelling (number/input_number)

Alle andere sensoren en schakelaars zijn optioneel — hoe meer je koppelt, hoe slimmer de sturing.
