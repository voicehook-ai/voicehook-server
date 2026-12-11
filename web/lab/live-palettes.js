// Aus voicehook.ai live (voice.html PALETTES), 2026-10-11 extrahiert. Nur Daten.
window.VH_PALETTES = {
  // Eis: cyan-blau, dunkler · sandgelbe Satelliten als Wärme-Akzent · Maus = warm orange (Sonne auf Eis)
  ice:    { hueStart: 0.55, hueRange:  0.13, satFloor: 0.65, litMul: 0.78,
            satH: 0.13, satS: 0.85, satL: 0.55 },
  // Erde: Erdball-Emoji 🌍 — exakt 3 Planeten-Töne im Donut (Sand · Grün · Ozean-
  // Blau), weiße Satelliten (Wolken), Maus = braun↔grün-Cycle (Landmassen).
  // discrete[hues|sats|lits] zwingt fNorm in 3 feste Buckets statt Gradient.
  earth:  { hueStart: 0.10, hueRange:  0.50, satFloor: 0.85, litMul: 0.62,
            satH: 0.0,  satS: 0.0,  satL: 0.85,
            mR: 0,    mG: 0,    mB: 0,    earthMouse: true,   zoom: 0.42,
            discrete: {
              hues: [0.11, 0.33, 0.60],     // Sand · Grün · Ozean-Blau
              sats: [0.55, 0.85, 0.95],
              lits: [0.55, 0.42, 0.40],
              // Flächenanteile (seit Rang-Normierung exakt). Kalibriert auf das
              // zeitliche Mittel des bisherigen Looks (gemessen 100 Proben,
              // Cluster 0,5: Sand 0,13 · Grün 0,14 · Ozean 0,73), Optik bleibt.
              weights: [0.13, 0.14, 0.73]
            } },
  // Zebra: 2 Buckets schwarz/weiß; Muster = verzweigte, geschwungene Streifen
  // variabler Breite mit Y-Gabelungen (vhBuildSpatialLUT 'stripes').
  zebra:  { hueStart: 0.0, hueRange: 0.0, satFloor: 0.0, litMul: 0.95,
            satH: 0.0, satS: 0.0, satL: 0.95,
            mR: 0.9, mG: 0.9, mB: 0.9,
            spatial: 'stripes',
            furSoftness: 0.20,
            discrete: {
              hues: [0.0, 0.0],            // beide grau
              sats: [0.0, 0.0],            // entsättigt
              lits: [0.92, 0.06],          // weiß · fast-schwarz
              weights: [0.50, 0.50]        // gleich verteilt
            } },
  // Giraffe: cream-base mit jigsaw-russet-patches. 4 Buckets — cream/light-tan-
  // rim/russet-body/dark-center. Rim entsteht via distance-to-second-nearest-
  // seed im voronoi-pattern (siehe vhBuildSpatialLUT). furSoftness=0.30 → ±5%
  // lit-jitter pro Partikel für Fell-Korn.
  giraffe:{ hueStart: 0.10, hueRange: 0.05, satFloor: 0.5, litMul: 0.60,
            satH: 0.10, satS: 0.55, satL: 0.70,
            mR: 0.6, mG: 0.35, mB: 0.12,
            spatial: 'voronoi',
            furSoftness: 0.30,
            discrete: {
              hues: [0.10, 0.09, 0.07, 0.06],   // cream · light-tan · russet · dark
              sats: [0.40, 0.55, 0.65, 0.55],
              lits: [0.75, 0.45, 0.32, 0.18],
              weights: [0.45, 0.10, 0.30, 0.15] // patches dominate, cream visible
            } },
  // Leopard: sandy-fur-base mit rosette-rings (5 tiers für echtes Fell-Look).
  // tiers: base→darker-tan→amber-mid→brown-rim→near-black-core. spots-pattern
  // mapped via 5-stufiger Distanz-Falloff. furSoftness=0.30 für Fell-Korn.
  leopard:{ hueStart: 0.10, hueRange: 0.04, satFloor: 0.5, litMul: 0.55,
            satH: 0.10, satS: 0.55, satL: 0.55,
            mR: 0.75, mG: 0.50, mB: 0.20,
            spatial: 'spots',
            furSoftness: 0.30,
            discrete: {
              hues: [0.10, 0.09, 0.07, 0.06, 0.05],
              sats: [0.45, 0.50, 0.70, 0.55, 0.30],
              lits: [0.55, 0.42, 0.28, 0.15, 0.05],
              weights: [0.50, 0.20, 0.15, 0.10, 0.05]
            } },
  // Tiger: Orange mit hellerem Bauch (Innenrand), dunkle unregelmäßige Streifen,
  // die von außen keilförmig nach innen zulaufen, teils doppelt oder gebrochen
  // (vhBuildSpatialLUT 'tiger-stripes'). Buckets: Orange · Bauch · Saum · Schwarz.
  tiger:  { hueStart: 0.06, hueRange: 0.04, satFloor: 0.95, litMul: 0.85,
            satH: 0.06, satS: 1.0, satL: 0.55,
            mR: 1.0, mG: 0.55, mB: 0.0,
            spatial: 'tiger-stripes',
            furSoftness: 0.30,
            discrete: {
              hues: [0.065, 0.075, 0.04, 0.03],
              sats: [1.00, 0.95, 0.90, 0.60],
              lits: [0.46, 0.60, 0.24, 0.05],   // Orange · Hell-Orange-Bauch · Rost-Saum · Schwarz
              weights: [0.55, 0.20, 0.10, 0.15]
            } },
  // Feuer: tiefes Rot → Orange → Gelb · gelbe Funken · Maus = glühende Ember-Orange
  fire:   { hueStart: 0.99, hueRange:  0.14, satFloor: 0.95, litMul: 0.82,
            satH: 0.13, satS: 0.98, satL: 0.55,
            mR: 1.0,  mG: 0.35, mB: 0.05 },
  // Lagune (Kachel "Wasser", Olli 01.10.): 4:1 Blau zu Türkis/Mint, große
  // zusammenhängende Flächen. Reihenfolge = Rauschhöhe: Mint im Kern der
  // Türkis-Inseln, Dunkelblau in der Tiefe. weights = Flächenanteile.
  // Korallenwelt (Produktentscheidung 18.10., Variante C): 7 % Magenta + 2 % Koralle als einzelne Pixel gestreut
  lagoon: { sprinkle: [{ h: 0.885, s: 0.95, l: 0.52, p: 0.07 }, { h: 0.975, s: 0.85, l: 0.55, p: 0.02 }],
            hueStart: 0.616, hueRange: 0.05, satFloor: 0.6, litMul: 0.62,
            satH: 0.479, satS: 0.9, satL: 0.6,
            mR: 1.00, mG: 0.60, mB: 0.20,
            discrete: {
              //      Mint #5fe0d0 · Türkis #1fb5a6 · Hellblau #4c8dff · Blau #2d63e0 · Dunkelblau #1d3fc4
              // Helligkeiten unter den Hex-Werten: additives Rendering addiert
              // überlappende Punkte, sonst verwäscht Blau zu Lavendel und das
              // Dunkelblau verschwindet (gemessen: Pixel-Blau 0,56 statt 0,80).
              hues:    [0.479, 0.483, 0.606, 0.616, 0.633],
              sats:    [0.80, 0.85, 1.00, 0.95, 0.95],
              lits:    [0.46, 0.32, 0.46, 0.34, 0.24],
              weights: [0.05, 0.12, 0.18, 0.27, 0.38],   // 17 % Mint/Türkis · 83 % Blau (Pixel ~79 %)
              scale: 0.6                       // Inseln ~1,7x größer als Erde
            } },
  // Wasser: tiefblau · cyan-Schaumkronen · Maus = warm orange (default)
  water:  { hueStart: 0.65, hueRange:  0.05, satFloor: 0.92, litMul: 0.72,
            satH: 0.50, satS: 0.90, satL: 0.55,
            mR: 1.00, mG: 0.60, mB: 0.20 },
  // Luft: weiß-grau · reines Azul-Blau Satelliten · Maus = schwarz (Fade)
  air:    { hueStart: 0.55, hueRange:  0.10, satFloor: 0.10, litMul: 1.00,
            satH: 0.62, satS: 1.00, satL: 0.50,
            mR: 0,    mG: 0,    mB: 0 },
  // Wald: tiefes dunkelgrün → dunkeltürkis · Maus = grell-orange wie Satelliten
  forest: { hueStart: 0.32, hueRange:  0.16, satFloor: 0.78, litMul: 0.30,
            satH: 0.10, satS: 0.95, satL: 0.55,
            mR: 1.00, mG: 0.55, mB: 0.10 },
  // Planetengrößen (Produktentscheidung 07.10. "Größe auch anpassen"): zoom = Startwert des
  // Zoom-Reglers je Style, verankert an Inhabers Vorgaben Erde 0,42 und Pluto 0,33:
  //   zoom = 0,42 * (D / D_Erde)^a,  a = ln(0,33/0,42) / ln(2376,6/12756,2) = 0,1435
  // Äquatordurchmesser (NASA Planetary Fact Sheet, km) und Ergebnis:
  //   Merkur 4879 -> 0,366 (kein Style) · Mars 6792 -> 0,384 · Venus 12104 -> 0,417
  //   Erde 12756 -> 0,420 · Neptun 49528 -> 0,510 · Saturn 120536 -> 0,580
  //   Jupiter 142984 -> 0,594 · Pluto 2377 -> 0,330. Flora, Frost, Ozean erdgroß 0,420.
  // Die Untergrenze des Reglers sinkt nur für diese Styles (vhZoomMinNow), ein
  // eigener Nutzer-Zoom bleibt.
  // Planeten (Produktentscheidung 06.10., "alles realistischer"): Farben per k-means aus
  // gemeinfreien NASA-Fotos gemessen (je Cluster Ton, Sättigung, Helligkeit,
  // sortiert nach Helligkeit), Struktur über das Muster 'bands' (vhBuildSpatialLUT,
  // Aufbau je Style in bands). Helligkeit 1:1 wie im Foto (litMul 1, Basis 1,0).
  // Venus: NASA PIA23791 "Venus from Mariner 10" (linke, unbearbeitete Ansicht).
  // Gelblich-weiße, fast strukturlose Wolkendecke mit leichten V-Streifen.
  // 07.10. Dark-Theme-Kompensation: zwischen den Punkten scheint Schwarz durch und
  // ließ die Fotowerte grau wirken. Töne daher wärmer (Creme bis Ocker, Ton 0,10
  // bis 0,12), satter und heller als gemessen, Basis-Helligkeit 1,12 (VH_STYLE_BRIGHT).
  venus:  { hueStart: 0.08, hueRange: 0.02, satFloor: 0.1, litMul: 1.0,
            satH: 0.11, satS: 0.45, satL: 0.86,
            mR: 0.95, mG: 0.88, mB: 0.72,
            spatial: 'bands', furSoftness: 0.15, zoom: 0.417,
            bands: { layers: [2, 3, 3, 2, 3, 3, 2, 3, 3, 2], warp: 0.10, turb: 0.9,
                     chevron: { k: 4, a: 0.35 },
                     patches: [{ f: 0.7, off: 2.3, top: [[0.10, 1]] }, { f: 1.4, off: 6.1, top: [[0.03, 0]] }] },
            discrete: {
              //      Ocker-Schleier #b89a68 · Sand #d2b98a · Creme #e5d4ad · Gelbweiß #f2e8d2
              //      (gemessen #767779 · #a7a8a9 · #cccbca · #e8e6e3, siehe oben)
              hues: [0.104, 0.112, 0.115, 0.118],
              sats: [0.50, 0.56, 0.62, 0.66],
              lits: [0.30, 0.44, 0.59, 0.76],
              weights: [0.10, 0.19, 0.29, 0.42]
            } },
  // Mars: NASA PIA01592 "A Closer Hubble Encounter With Mars - Syrtis Major" (Hubble).
  // Rostrot mit großen dunklen Regionen (Syrtis Major), Polkappen an den Rändern.
  mars:   { hueStart: 0.04, hueRange: 0.02, satFloor: 0.5, litMul: 1.0,
            satH: 0.785, satS: 0.114, satL: 0.75,
            mR: 0.82, mG: 0.48, mB: 0.36,
            spatial: 'bands', furSoftness: 0.20, zoom: 0.384,
            // 07.10.: Polkappen breiter und weiß (#f2f2f4), Syrtis Major größer, dunkler
            // Kern geschlossener (core 0,6, weniger rau), Mare Acidalium dazu.
            bands: { layers: [5, 3, 3, 3, 3, 3, 3, 3, 3, 5], widths: [1.3, 1, 1, 1, 1, 1, 1, 1, 1, 1.1], warp: 0.12,
                     patches: [{ f: 0.8, off: 3.1, top: [[0.05, 0], [0.16, 1], [0.32, 2]], keep: [5] },
                               { f: 1.7, off: 7.7, top: [[0.03, 4]], keep: [5] }],
                     // Syrtis Major (dunkler Keil) und Mare Acidalium/Erythraeum
                     spots: [{ th: 0.9, u: 0.05, w: 1.5, h: 0.80, b: 0, rim: 1, core: 0.62, rough: 0.35 },
                             { th: 3.9, u: 0.30, w: 1.5, h: 0.50, b: 1, rim: 2, core: 0.5, rough: 0.6 }] },
            discrete: {
              //      Syrtis #3f2f2c · #806159 · #a46d59 · #d17b5d · #a18d94 · Polkappe #f2f2f4
              hues: [0.025, 0.028, 0.033, 0.028, 0.945, 0.650],
              sats: [0.200, 0.367, 0.576, 0.707, 0.145, 0.10],
              lits: [0.045, 0.158, 0.236, 0.374, 0.311, 0.86],
              weights: [0.07, 0.25, 0.25, 0.35, 0.04, 0.04]
            } },
  // Jupiter: NASA PIA04866 "Cassini Jupiter Portrait" (Cassini, True Color),
  // Großer Roter Fleck direkt gemessen. Viele schmale, ungleich breite Bänder mit
  // turbulenten Kanten; Fleck oval, etwa zwei Bänder hoch (Breite : Höhe 1,3).
  // 07.10.: Fleck deutlich: ziegelorange statt Bandbraun, so hoch wie zwei Bänder
  // (Breite : Höhe 1,55 wie im Foto, 16 350 x 10 550 km), heller Saum (die "Bucht"
  // in der Südäquatorzone), doppelte Partikeldichte im Oval (dens). Bandkanten mit
  // feinen Wirbeln (eddy) zusätzlich zur groben Verwirbelung.
  jupiter:{ hueStart: 0.08, hueRange: 0.03, satFloor: 0.2, litMul: 1.0,
            satH: 0.944, satS: 0.107, satL: 0.78,
            mR: 0.55, mG: 0.42, mB: 0.27,
            spatial: 'bands', furSoftness: 0.15, zoom: 0.594,
            bands: { layers:  [1, 4, 0, 5, 2, 4, 1, 5, 0, 3, 5, 2, 4, 1],
                     widths:  [1.0, 0.6, 1.3, 0.8, 1.5, 0.5, 1.1, 0.7, 1.4, 0.6, 0.9, 1.2, 0.6, 1.0],
                     warp: 0.06, turb: 3.2, eddy: { a: 0.05, f: 9.0 },
                     patches: [{ f: 3.4, off: 4.4, top: [[0.04, 5]] }],
                     spots: [{ th: 1.1, u: -0.30, w: 0.48, h: 0.31, b: 6, rim: 7, core: 0.5, rough: 0.10, dens: 2.0 }] },
            discrete: {
              //      #695e51 · #867869 · #a28971 · #a4968c · #bbaaa1 · #cec2c6 · Fleck #b95b33 · Fleck-Saum #e7dccb (lits linear, etwa HSL-L hoch 2,2)
              //      (Fleck gemessen #8b6b45, Saum #9d886b: im Ring zu schwach, Kontrast angehoben)
              hues: [0.084, 0.080, 0.072, 0.065, 0.054, 0.946, 0.050, 0.100],
              sats: [0.264, 0.256, 0.373, 0.172, 0.165, 0.092, 0.780, 0.420],
              lits: [0.112, 0.190, 0.263, 0.317, 0.427, 0.578, 0.200, 0.690],
              weights: [0.13, 0.22, 0.15, 0.18, 0.18, 0.13, 0.005, 0.005]
            } },
  // Saturn: NASA PIA05389 "Saturn in Color" (Cassini, Natural Color), Planet und Ring
  // getrennt gemessen. Innen der Planet mit feinen blassen Bändern, außen der Ring:
  // C-Ring, heller B-Ring, Cassini-Teilung (dunkle Lücke), A-Ring.
  saturn: { hueStart: 0.08, hueRange: 0.02, satFloor: 0.2, litMul: 1.0,
            satH: 0.085, satS: 0.486, satL: 0.76,
            mR: 0.87, mG: 0.76, mB: 0.64,
            spatial: 'bands', furSoftness: 0.10, zoom: 0.580,
            // 07.10.: Cassini-Teilung im Verhältnis zum A-Ring (4 700 : 14 600 km) breiter
            // (0,22 -> 0,40), Lücke ganz schwarz, B- und A-Ring heller für den Kontrast.
            bands: { layers: [0, 2, 1, 2, 0, 2, 1, 2, 0, 2, 3, 4, 6, 3, 5, 3, 5],
                     widths: [0.35, 0.45, 0.4, 0.3, 0.5, 0.35, 0.45, 0.4, 0.3, 0.4, 0.35, 0.5, 1.5, 0.40, 0.75, 0.06, 0.3],
                     warp: 0.012, turb: 1.0 },
            discrete: {
              //      Planet #84756c · #b69e87 · #dfc2a3 · Lücke #262529 · C-Ring #535256 · A-Ring #726f6e · B-Ring #7b7876
              //      07.10.: Lücke #000000, A-Ring #a49c94, B-Ring #c9bdae (heller als gemessen)
              hues: [0.058, 0.074, 0.078, 0.707, 0.707, 0.080, 0.090],
              sats: [0.212, 0.318, 0.415, 0.000, 0.049, 0.080, 0.180],
              lits: [0.190, 0.355, 0.552, 0.000, 0.089, 0.340, 0.500],
              weights: [0.12, 0.25, 0.25, 0.08, 0.06, 0.12, 0.12]
            } },
  // Neptun: NASA PIA01492 (Voyager 2, Grün- und Orangefilter), Zirren = hellste 0,1 %.
  // Tiefes Azur, dunkler Fleck mit weißem Begleiter, wenige helle Zirren.
  neptune:{ hueStart: 0.64, hueRange: 0.02, satFloor: 0.5, litMul: 1.0,
            satH: 0.545, satS: 0.972, satL: 0.75,
            mR: 0.50, mG: 0.86, mB: 0.99,
            spatial: 'bands', furSoftness: 0.15, zoom: 0.510,
            // 07.10.: Fleck größer und dunkelblau statt schwarz (sonst liest er sich als
            // Loch), Zirren weiß statt Cyan, mehr und längere Zirrenbänder.
            bands: { layers: [1, 2, 3, 4, 4, 3, 4, 3, 2, 3, 2, 1], warp: 0.12,
                     streaks: { us: [-0.62, -0.05, 0.28, 0.74], w: 0.06, f: 1.2, thr: 0.56, b: 5 },
                     // Großer Dunkler Fleck (etwa Erdgröße, ~8 % des Umfangs) mit weißem Begleiter
                     spots: [{ th: 2.2, u: -0.35, w: 0.80, h: 0.34, b: 0, rim: 1, core: 0.6, rough: 0.2 },
                             { th: 2.3, u: -0.76, w: 0.42, h: 0.08, b: 5, rough: 0.15 }] },
            discrete: {
              //      Fleck #121c5e · #272e71 · #3140a3 · #3850cf · #446cfa · Zirren #e3f3fb
              hues: [0.640, 0.659, 0.656, 0.655, 0.650, 0.560],
              sats: [0.800, 0.781, 0.845, 0.881, 0.911, 0.700],
              lits: [0.050, 0.093, 0.198, 0.332, 0.507, 0.850],
              weights: [0.12, 0.15, 0.23, 0.21, 0.28, 0.01]
            } },
  // Pluto: NASA PIA19857 "Pluto in True Color" (New Horizons LORRI + Ralph;
  // NASA/JHUAPL/SwRI), Herz = hellste 3 %. Helles Herz (Tombaugh Regio, Sputnik
  // Planitia), dunkle rotbraune Cthulhu Macula, dazwischen marmoriertes Beige und
  // Pfirsich. zoom: Startwert des Zoom-Reglers (Produktentscheidung 07.10. "pluto 33", ersetzt
  // ringScale 0,67), ein eigener Nutzer-Zoom bleibt. emotion: Feld für die
  // Emotionsfärbung (Mechanik kommt aus einem anderen PR).
  pluto:  { hueStart: 0.077, hueRange: 0.01, satFloor: 0.3, litMul: 1.0,
            satH: 0.077, satS: 0.578, satL: 0.80,
            mR: 0.91, mG: 0.79, mB: 0.68,
            spatial: 'bands', furSoftness: 0.25, zoom: 0.33, emotion: true,
            // 07.10.: Herz klar: zwei Loben (Sputnik Planitia links, größer und am
            // hellsten; Ostlobus etwas dunkler) plus Spitze nach unten, fast weiß, ohne
            // weichen Saum, 1,6-fache Dichte; Cthulhu direkt daneben als dunkler Kontrast.
            bands: { layers: [3], warp: 0,
                     patches: [{ f: 1.1, off: 5.5, top: [[0.12, 4]], low: [[0.25, 2]] },
                               { f: 2.3, off: 1.9, top: [[0.08, 5]], low: [[0.06, 1]] }],
                     spots: [{ th: 3.9, u: 0.15, w: 2.3, h: 0.62, b: 0, rim: 1, core: 0.55, rough: 0.4 },
                             { th: 5.62, u: 0.22, w: 0.80, h: 0.62, b: 7, rough: 0.15, dens: 1.6 },
                             { th: 5.38, u: -0.42, w: 0.48, h: 0.42, b: 6, rough: 0.10, dens: 1.6 },
                             { th: 5.10, u: 0.12, w: 0.95, h: 0.78, b: 6, rough: 0.12, dens: 1.6 }] },
            discrete: {
              //      #37210f · #674e39 · #8b6e56 · #a98a6f · #c4a386 · #dbba9d · Herz #f0e2cf · Ostlobus #e8d5bd
              //      (Herz gemessen #e9c9ad = hellste 3 %, im Ring zu nah am Beige, angehoben)
              hues: [0.052, 0.062, 0.063, 0.067, 0.068, 0.069, 0.085, 0.090],
              sats: [0.778, 0.536, 0.470, 0.428, 0.397, 0.389, 0.550, 0.480],
              lits: [0.021, 0.088, 0.176, 0.278, 0.395, 0.523, 0.740, 0.640],
              weights: [0.13, 0.12, 0.18, 0.20, 0.23, 0.06, 0.04, 0.04]
            } },
  // Erfundene Planeten (Produktentscheidung 06.10.), realistisch wie die echten.
  // Flora: Grüntöne aus NASA PIA11420 "Mato Grosso, Brazil" (Landsat, dichter
  // Regenwald, linke Ansicht), Fluss und Wolken aus NASA ISS074-E-0492148 "The Ucayali
  // River in the lowland Amazon rainforest". Moos- bis Smaragdgrün, Wald-Körnung,
  // Lichtungen, mäandernde Flüsse, weiße Wolkenschleier.
  flora:  { hueStart: 0.35, hueRange: 0.05, satFloor: 0.5, litMul: 1.0,
            satH: 0.603, satS: 0.189, satL: 0.77,
            mR: 0.73, mG: 0.76, mB: 0.81,
            spatial: 'bands', furSoftness: 0.45, zoom: 0.42,
            bands: { layers: [0], warp: 0,
                     patches: [{ f: 1.4, off: 2.7, top: [[0.30, 2]] }, { f: 1.0, off: 5.2, low: [[0.22, 1]] },
                               { f: 2.6, off: 9.3, top: [[0.035, 4], [0.09, 3]] },
                               { f: 1.9, off: 13.1, top: [[0.06, 6]] }],
                     lines: [{ f: 0.8, off: 2.2, w: 0.010, b: 5 }, { f: 1.5, off: 8.4, w: 0.006, b: 5 }] },
            discrete: {
              //      #0f6219 · #1e5d36 · #19721f · #467d5f · #8ebe99 · Fluss #7f7275 · Wolken #bac2cf
              hues: [0.340, 0.375, 0.338, 0.395, 0.366, 0.964, 0.606],
              sats: [0.925, 0.788, 0.891, 0.540, 0.311, 0.116, 0.150],
              lits: [0.063, 0.061, 0.089, 0.133, 0.393, 0.190, 0.557],
              weights: [0.40, 0.18, 0.25, 0.05, 0.03, 0.03, 0.06]
            } },
  // Frost: Farben aus NASA Earth Observatory "Matusevich Glacier" (EO-1 ALI, Ostantarktis,
  // images.nasa.gov GSFC_20171208_Archive_e001938), rötliche Lineae aus NASA PIA19048
  // "Europa Stunning Surface" (Galileo). Gletscherblau bis Weiß, Schneeflächen,
  // bläuliche Tiefen, Spalten als feine dunkle Linien, Pressrücken mit Schattensaum.
  frost:  { hueStart: 0.59, hueRange: 0.02, satFloor: 0.2, litMul: 1.0,
            satH: 0.127, satS: 0.18, satL: 0.85,
            mR: 0.53, mG: 0.59, mB: 0.66,
            spatial: 'bands', furSoftness: 0.20, zoom: 0.42,
            // 07.10.: Spalten als zusammenhängende Linien: breiter (die Punktabstände
            // rissen die feinen Linien auf) und niederfrequenter, also länger gezogen.
            bands: { layers: [2], warp: 0,
                     patches: [{ f: 0.9, off: 1.3, top: [[0.22, 4], [0.40, 3]] }, { f: 0.7, off: 4.1, low: [[0.16, 1]] }],
                     lines: [{ f: 1.2, off: 1.0, w: 0.038, b: 0 }, { f: 2.0, off: 6.0, w: 0.026, b: 0 },
                             { f: 1.0, off: 3.0, w: 0.020, b: 4, rim: 0.022, rb: 1 },
                             { f: 0.6, off: 8.0, w: 0.016, b: 5 }] },
            discrete: {
              //      Spalte #244d7e · Tiefe #5a6e88 · Gletscher #8796a9 · #adb2b7 · Schnee #dfdcd2 · Linea #c09a81
              hues: [0.617, 0.605, 0.599, 0.585, 0.127, 0.056],
              sats: [0.844, 0.413, 0.242, 0.062, 0.151, 0.412],
              lits: [0.113, 0.174, 0.320, 0.446, 0.691, 0.373],
              weights: [0.06, 0.16, 0.40, 0.18, 0.18, 0.02]
            } },
  // Ozean: NASA ISS071-E-449837 "The clear blue waters surrounding The Bahamas" (ISS).
  // Tiefenwechsel von Türkis bis Tiefblau, Wellenzüge wandern über den Ring
  // (bands.wave, Phase im Renderloop), Glitzerpunkte; bei reduzierter Bewegung still.
  // 07.10. (Inhaber "Kringel dreht, schwäch das ab", "Wassereffekt verbessern"):
  // Drehung halb so schnell (spin 0,5), Wellen halbe Amplitude (Summe a1..a3 0,22
  // statt 0,45) und halbe Geschwindigkeit, drei überlagerte Züge mit Pendel statt
  // gleichmäßigem Lauf, Glitzer nur in einer Glanzzone auf Wellenkämmen. Tiefen in
  // sieben Stufen Tiefblau -> Flachwasser-Türkis, Übergänge weich gestreut (soft).
  ocean:  { hueStart: 0.59, hueRange: 0.04, satFloor: 0.4, litMul: 1.0,
            satH: 0.575, satS: 0.504, satL: 0.87,
            mR: 0.80, mG: 0.87, mB: 0.93,
            spatial: 'bands', furSoftness: 0.10, zoom: 0.42, spin: 0.5,
            bands: { layers: [1], warp: 0,
                     patches: [{ f: 0.6, off: 2.0, low: [[0.22, 0], [0.38, 6]], soft: 0.05 },
                               { f: 0.8, off: 7.0, top: [[0.05, 4], [0.11, 3], [0.19, 2]], soft: 0.06 },
                               { f: 2.2, off: 11.0, top: [[0.02, 5]] }],
                     wave: { k: 9, kr: 2.0, k2: 23, kr2: 5.0, k3: 61, swirl: 1.4,
                             a1: 0.11, a2: 0.07, a3: 0.04, speed: 1.75,
                             glint: 0.05, glintZone: 0.55, crest: 0.12 } },
            discrete: {
              //      Tiefe #36609c · #5982b8 · Übergang #5b98c4 · #55a5c7 · Flach #63bcda · Gischt #ccdfee · #4773a8
              //      (lits linear wie überall: etwa HSL-Helligkeit des Hex-Werts hoch 2,2)
              hues: [0.598, 0.612, 0.570, 0.568, 0.557, 0.578, 0.612],
              sats: [0.780, 0.655, 0.640, 0.726, 0.698, 0.464, 0.723],
              lits: [0.160, 0.290, 0.300, 0.331, 0.413, 0.729, 0.227],
              weights: [0.22, 0.45, 0.08, 0.07, 0.05, 0.02, 0.11]
            } },
};
