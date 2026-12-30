/* Conjunction Lab — browser controller.
 *
 * FastAPI supplies pre-propagated ECEF trajectories and close-approach events. This file turns
 * them into a CesiumJS scene (3D globe or 2D map), a playback timeline, and the live screening UI.
 */
(() => {
  "use strict";

  const COLORS = {
    primary: "#5adcfb",
    secondary: "#ffb454",
    tca: "#ff6078",
  };

  const GIBS_BLUE_MARBLE_URL =
    "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/" +
    "BlueMarble_ShadedRelief_Bathymetry/default/GoogleMapsCompatible_Level8/{z}/{y}/{x}.jpeg";

  const TRAIL_SAMPLES = 74;
  const SUGGESTION_LIMIT = 48;
  const MONTHS = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
  ];

  const dom = {
    cesium: document.getElementById("cesiumContainer"),
    sceneLabels: document.getElementById("scene-labels"),
    bootOverlay: document.getElementById("boot-overlay"),
    bootStatus: document.getElementById("boot-status"),
    tabDemo: document.getElementById("tab-demo"),
    tabLive: document.getElementById("tab-live"),
    demoPanel: document.getElementById("demo-panel"),
    livePanel: document.getElementById("live-panel"),
    replayDemoBtn: document.getElementById("replay-demo-btn"),
    screenForm: document.getElementById("screen-form"),
    satSearch: document.getElementById("sat-search"),
    satHint: document.getElementById("sat-hint"),
    satSuggestions: document.getElementById("sat-suggestions"),
    windowHours: document.getElementById("window-hours"),
    thresholdKm: document.getElementById("threshold-km"),
    screenBtn: document.getElementById("screen-btn"),
    catalogStatus: document.getElementById("catalog-status"),
    catalogDot: document.getElementById("catalog-dot"),
    catalogStatusText: document.getElementById("catalog-status-text"),
    resultsTitle: document.getElementById("results-title"),
    resultsCount: document.getElementById("results-count"),
    resultsMeta: document.getElementById("results-meta"),
    results: document.getElementById("results"),
    mode3d: document.getElementById("mode-3d"),
    mode2d: document.getElementById("mode-2d"),
    viewOverview: document.getElementById("view-overview"),
    viewCloseup: document.getElementById("view-closeup"),
    encounterCard: document.getElementById("encounter-card"),
    encSeverity: document.getElementById("enc-severity"),
    encTag: document.getElementById("enc-tag"),
    encTitle: document.getElementById("enc-title"),
    encMiss: document.getElementById("enc-miss"),
    encRel: document.getElementById("enc-rel"),
    encTca: document.getElementById("enc-tca"),
    encLocation: document.getElementById("enc-location"),
    legendPrimary: document.getElementById("legend-primary"),
    legendSecondary: document.getElementById("legend-secondary"),
    viewHint: document.getElementById("view-hint"),
    playback: document.getElementById("playback"),
    playToggle: document.getElementById("play-toggle"),
    clockReadout: document.getElementById("clock-readout"),
    clockDate: document.getElementById("clock-date"),
    timeline: document.getElementById("timeline"),
    tcaTick: document.getElementById("tca-tick"),
    timelineStart: document.getElementById("timeline-start"),
    timelineEnd: document.getElementById("timeline-end"),
    jumpTca: document.getElementById("jump-tca"),
    speedSelect: document.getElementById("speed-select"),
    toast: document.getElementById("toast"),
  };

  const state = {
    viewer: null,
    dataSource: null,
    sceneMode: "3D",
    mode: "demo",
    payload: null,
    demoPayload: null,
    liveResult: null,
    liveSelectedEventId: null,
    livePayloadCache: new Map(),
    eventSeq: 0,
    objects: [],
    orbitEntities: [],
    labels: [],
    tcaCartesian: null,
    playback: {
      playing: false,
      speed: 30,
      startMs: 0,
      endMs: 0,
      tcaMs: 0,
      initialMs: 0,
      currentMs: 0,
      lastFrameMs: 0,
    },
    catalog: null,
    catalogLoading: false,
    catalogLoaded: false,
    catalogError: null,
    selectedCatalogItem: null,
    suggestions: [],
    activeSuggestion: -1,
    screenInFlight: false,
    toastTimer: 0,
    morphRemover: null,
    morphTimer: 0,
  };

  // ---------------------------------------------------------------------------------------------
  // Small utilities
  // ---------------------------------------------------------------------------------------------

  const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
  const pad = (value, width = 2) => String(value).padStart(width, "0");
  const integer = (value) => Math.round(value).toLocaleString("en-US");

  function formatDateTime(ms, options = {}) {
    const { millis = false, year = true, seconds = true } = options;
    const date = new Date(ms);
    const datePart = year
      ? `${pad(date.getUTCDate())} ${MONTHS[date.getUTCMonth()]} ${date.getUTCFullYear()}`
      : `${pad(date.getUTCDate())} ${MONTHS[date.getUTCMonth()]}`;
    let time = `${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}`;
    if (seconds) time += `:${pad(date.getUTCSeconds())}`;
    if (millis) time += `.${pad(date.getUTCMilliseconds(), 3)}`;
    return `${datePart} · ${time} UTC`;
  }

  function formatClock(ms) {
    const date = new Date(ms);
    return `${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(date.getUTCSeconds())}`;
  }

  function formatClockDate(ms) {
    const date = new Date(ms);
    return `${pad(date.getUTCDate())} ${MONTHS[date.getUTCMonth()]} ${date.getUTCFullYear()} · UTC`;
  }

  function formatTimeOnly(ms) {
    const date = new Date(ms);
    return `${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(date.getUTCSeconds())} UTC`;
  }

  function formatMiss(km) {
    if (km < 10) return km.toFixed(3);
    if (km < 100) return km.toFixed(2);
    return km.toFixed(1);
  }

  function formatHemisphere(value, positive, negative) {
    return `${Math.abs(value).toFixed(3)}°${value >= 0 ? positive : negative}`;
  }

  function setMetric(node, value, unit) {
    node.replaceChildren(
      document.createTextNode(`${value} `),
      Object.assign(document.createElement("em"), { textContent: unit }),
    );
  }

  function showToast(message, timeoutMs = 6500) {
    window.clearTimeout(state.toastTimer);
    dom.toast.textContent = message;
    dom.toast.classList.add("is-visible");
    state.toastTimer = window.setTimeout(() => {
      dom.toast.classList.remove("is-visible");
    }, timeoutMs);
  }

  async function readJson(response) {
    const text = await response.text();
    if (!text) return {};
    try {
      return JSON.parse(text);
    } catch {
      return { detail: text.slice(0, 400) };
    }
  }

  function apiErrorMessage(data, fallback) {
    const detail = data && data.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      const messages = detail
        .map((item) => (item && typeof item.msg === "string" ? item.msg : null))
        .filter(Boolean);
      if (messages.length) return messages.join("; ");
    }
    return fallback;
  }

  function setBootStatus(text) {
    dom.bootStatus.textContent = text;
  }

  // ---------------------------------------------------------------------------------------------
  // SVG icons used by Cesium billboards (data URIs keep the app asset-free at runtime)
  // ---------------------------------------------------------------------------------------------

  function satelliteIconDataUri(color) {
    const svg = `
      <svg xmlns="http://www.w3.org/2000/svg" width="96" height="96" viewBox="0 0 96 96">
        <defs>
          <radialGradient id="g" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stop-color="${color}" stop-opacity="0.55"/>
            <stop offset="42%" stop-color="${color}" stop-opacity="0.18"/>
            <stop offset="100%" stop-color="${color}" stop-opacity="0"/>
          </radialGradient>
        </defs>
        <circle cx="48" cy="48" r="46" fill="url(#g)"/>
        <g transform="rotate(-32 48 48)">
          <rect x="9" y="38" width="26" height="20" rx="3" fill="#071322" stroke="${color}" stroke-width="2.6"/>
          <path d="M15 38v20M22 38v20M29 38v20M9 48h26" stroke="${color}" stroke-width="1.5" opacity="0.85"/>
          <rect x="61" y="38" width="26" height="20" rx="3" fill="#071322" stroke="${color}" stroke-width="2.6"/>
          <path d="M67 38v20M74 38v20M81 38v20M61 48h26" stroke="${color}" stroke-width="1.5" opacity="0.85"/>
          <rect x="35" y="35" width="26" height="26" rx="5" fill="${color}" stroke="#f4fcff" stroke-width="2.2"/>
          <circle cx="48" cy="48" r="5" fill="#06111f"/>
          <path d="M48 28v7M48 61v7M48 28v7" stroke="${color}" stroke-width="2.6" stroke-linecap="round"/>
          <circle cx="48" cy="25" r="3" fill="#f4fcff"/>
        </g>
      </svg>`;
    return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg.trim())}`;
  }

  function tcaIconDataUri(color) {
    const svg = `
      <svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">
        <defs>
          <radialGradient id="g" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stop-color="${color}" stop-opacity="0.55"/>
            <stop offset="100%" stop-color="${color}" stop-opacity="0"/>
          </radialGradient>
        </defs>
        <circle cx="32" cy="32" r="31" fill="url(#g)"/>
        <rect x="20" y="20" width="24" height="24" rx="3" transform="rotate(45 32 32)" fill="#1a0710" stroke="${color}" stroke-width="4"/>
        <circle cx="32" cy="32" r="4.5" fill="#fff2f4"/>
      </svg>`;
    return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg.trim())}`;
  }

  // ---------------------------------------------------------------------------------------------
  // CesiumJS scene
  // ---------------------------------------------------------------------------------------------

  async function initViewer() {
    if (!window.Cesium) {
      throw new Error(
        "CesiumJS could not be loaded from the CDN. Check your internet connection and refresh.",
      );
    }

    setBootStatus("Initializing orbital viewer…");
    let viewer;
    try {
      viewer = new Cesium.Viewer(dom.cesium, {
        baseLayer: false,
        animation: false,
        timeline: false,
        baseLayerPicker: false,
        fullscreenButton: false,
        geocoder: false,
        homeButton: false,
        infoBox: false,
        navigationHelpButton: false,
        sceneModePicker: false,
        selectionIndicator: false,
        shouldAnimate: false,
      });
    } catch (error) {
      console.error(error);
      throw new Error(
        "WebGL could not start in this browser. Enable hardware acceleration or try a current " +
          "version of Chrome, Edge, Firefox, or Safari.",
      );
    }

    state.viewer = viewer;
    const scene = viewer.scene;
    const globe = scene.globe;

    // Render natively on high-DPI displays (capped so large windows stay smooth).
    viewer.useBrowserRecommendedResolution = false;
    viewer.resolutionScale = Math.min(window.devicePixelRatio || 1, 1.5);
    viewer.clock.shouldAnimate = false;
    viewer.clock.clockRange = Cesium.ClockRange.CLAMPED;

    scene.backgroundColor = Cesium.Color.fromCssColorString("#02040b");
    scene.highDynamicRange = false;
    scene.fxaa = true;
    scene.postProcessStages.fxaa.enabled = true;

    globe.baseColor = Cesium.Color.fromCssColorString("#07101f");
    globe.enableLighting = false;
    globe.showGroundAtmosphere = true;
    globe.showSkirts = false;
    globe.atmosphereHueShift = -0.02;
    globe.atmosphereSaturationShift = 0.08;
    globe.atmosphereBrightnessShift = 0.04;

    if (scene.skyAtmosphere) {
      scene.skyAtmosphere.show = true;
      scene.skyAtmosphere.hueShift = -0.03;
      scene.skyAtmosphere.saturationShift = 0.08;
      scene.skyAtmosphere.brightnessShift = 0.03;
    }
    if (scene.skyBox) {
      scene.skyBox.show = true;
    }
    if (scene.sun) scene.sun.show = false;
    if (scene.moon) scene.moon.show = false;
    if (scene.fog) scene.fog.enabled = true;

    const controller = scene.screenSpaceCameraController;
    controller.minimumZoomDistance = 250_000;
    controller.maximumZoomDistance = 90_000_000;
    controller.enableCollisionDetection = true;
    controller.inertiaSpin = 0.82;
    controller.inertiaTranslate = 0.82;
    controller.inertiaZoom = 0.75;

    const dataSource = new Cesium.CustomDataSource("conjunction");
    state.dataSource = dataSource;
    await viewer.dataSources.add(dataSource);

    setBootStatus("Loading NASA Blue Marble imagery…");

    // NASA GIBS Blue Marble (public, no token). Web Mercator tiles stop at ~85.05° latitude, so
    // the small polar gaps fall back to the globe's dark baseColor; everything else streams from
    // GIBS up to level 8 (~0.6 km/pixel at the equator).
    try {
      const gibsProvider = new Cesium.UrlTemplateImageryProvider({
        url: GIBS_BLUE_MARBLE_URL,
        maximumLevel: 8,
        credit: "NASA GIBS · Blue Marble",
      });
      const gibsLayer = viewer.imageryLayers.addImageryProvider(gibsProvider);
      gibsLayer.brightness = 0.95;
      gibsLayer.contrast = 1.08;
      gibsLayer.saturation = 1.08;
    } catch (error) {
      console.warn("NASA GIBS imagery failed to initialize; using dark globe base.", error);
    }

    viewer.camera.setView({
      destination: Cesium.Cartesian3.fromDegrees(100, 35, 28_000_000),
    });
    scene.postRender.addEventListener(updateSceneLabels);

    dom.cesium.addEventListener(
      "pointerdown",
      () => dom.viewHint.classList.add("is-hidden"),
      { passive: true },
    );
    dom.cesium.addEventListener(
      "wheel",
      () => dom.viewHint.classList.add("is-hidden"),
      { passive: true },
    );
  }

  function cartesianFromKm(vectorKm) {
    return Cesium.Cartesian3.fromElements(
      vectorKm[0] * 1000,
      vectorKm[1] * 1000,
      vectorKm[2] * 1000,
    );
  }

  // ---------------------------------------------------------------------------------------------
  // Screen-space labels (HTML overlay)
  // ---------------------------------------------------------------------------------------------
  // CesiumJS 1.148 clips glyph billboards when a label collection is rebuilt around a 3D <-> 2D
  // morph, so marker labels are rendered as a lightweight HTML layer that is projected from each
  // anchor's world position on every rendered frame. This keeps text crisp in both projections and
  // lets CSS handle stacking and contrast.

  const labelProjectionScratch = new Cesium.Cartesian2();

  function addSceneLabel({ text, variant, position, offset }) {
    const el = document.createElement("div");
    el.className = `scene-label scene-label-${variant}`;
    el.textContent = text;
    el.style.visibility = "hidden";
    dom.sceneLabels.append(el);
    state.labels.push({ el, position, offset, shown: false });
  }

  function clearSceneLabels() {
    for (const item of state.labels) item.el.remove();
    state.labels = [];
  }

  function updateSceneLabels() {
    if (!state.viewer || state.labels.length === 0 || !state.payload) return;
    const scene = state.viewer.scene;
    const in3d = scene.mode === Cesium.SceneMode.SCENE3D;
    const width = scene.canvas.clientWidth;
    const height = scene.canvas.clientHeight;
    const occluder = in3d
      ? new Cesium.EllipsoidalOccluder(scene.globe.ellipsoid, scene.camera.positionWC)
      : null;
    const time = state.viewer.clock.currentTime;

    for (const item of state.labels) {
      const anchor = typeof item.position === "function" ? item.position(time) : item.position;
      let screen = null;
      if (anchor) {
        let visible = !occluder || occluder.isPointVisible(anchor);
        if (visible) {
          screen = Cesium.SceneTransforms.worldToWindowCoordinates(
            scene,
            anchor,
            labelProjectionScratch,
          );
          visible =
            Boolean(screen) &&
            Number.isFinite(screen.x) &&
            Number.isFinite(screen.y) &&
            screen.x >= -48 &&
            screen.x <= width + 48 &&
            screen.y >= -48 &&
            screen.y <= height + 48;
        }
        if (!visible) screen = null;
      }
      if (!screen) {
        if (item.shown) {
          item.el.style.visibility = "hidden";
          item.shown = false;
        }
        continue;
      }
      const left = Math.round(screen.x + item.offset.x);
      const top = Math.round(screen.y + item.offset.y);
      item.el.style.transform = `translate3d(${left}px, ${top}px, 0) translateY(-50%)`;
      if (!item.shown) {
        item.el.style.visibility = "visible";
        item.shown = true;
      }
    }
  }

  function addOrbitObject(role, trajectory, colorCss) {
    const ds = state.dataSource;
    const color = Cesium.Color.fromCssColorString(colorCss);
    const positions = trajectory.ecef_km.map(cartesianFromKm);
    const isPrimary = role === "primary";

    const halo = ds.entities.add({
      name: `${trajectory.name} orbit halo`,
      polyline: {
        positions,
        width: 9,
        arcType: Cesium.ArcType.NONE,
        material: new Cesium.PolylineGlowMaterialProperty({
          glowPower: 0.1,
          taperPower: 1.0,
          color: color.withAlpha(0.26),
        }),
      },
    });

    const orbit = ds.entities.add({
      name: `${trajectory.name} orbit`,
      polyline: {
        positions,
        width: 2.1,
        arcType: Cesium.ArcType.NONE,
        material: new Cesium.PolylineGlowMaterialProperty({
          glowPower: 0.32,
          taperPower: 1.0,
          color,
        }),
      },
    });

    const trailEntity = ds.entities.add({
      name: `${trajectory.name} recent trail`,
      polyline: {
        positions: [positions[0], positions[Math.min(1, positions.length - 1)]],
        width: 4.4,
        arcType: Cesium.ArcType.NONE,
        material: new Cesium.PolylineGlowMaterialProperty({
          glowPower: 0.5,
          taperPower: 1.0,
          color: color.brighten(0.42, new Cesium.Color()),
        }),
      },
    });

    const sampledPosition = new Cesium.SampledPositionProperty();
    sampledPosition.setInterpolationOptions({
      interpolationDegree: 1,
      interpolationAlgorithm: Cesium.LinearApproximation,
    });
    for (let i = 0; i < trajectory.times_ms.length; i += 1) {
      sampledPosition.addSample(
        Cesium.JulianDate.fromDate(new Date(trajectory.times_ms[i])),
        positions[i],
      );
    }
    sampledPosition.forwardExtrapolationType = Cesium.ExtrapolationType.HOLD;
    sampledPosition.backwardExtrapolationType = Cesium.ExtrapolationType.HOLD;

    const marker = ds.entities.add({
      name: trajectory.name,
      position: sampledPosition,
      billboard: {
        image: satelliteIconDataUri(colorCss),
        width: 36,
        height: 36,
        horizontalOrigin: Cesium.HorizontalOrigin.CENTER,
        verticalOrigin: Cesium.VerticalOrigin.CENTER,
        scaleByDistance: new Cesium.NearFarScalar(2_000_000, 1.45, 70_000_000, 0.86),
      },
    });

    // At TCA the encounter marker and both satellites project onto almost the same pixels, so
    // stack the three labels vertically instead of letting them collide.
    addSceneLabel({
      text: trajectory.name,
      variant: isPrimary ? "primary" : "secondary",
      position: (time) => sampledPosition.getValue(time),
      offset: { x: 20, y: isPrimary ? -24 : 24 },
    });

    state.objects.push({ role, trajectory, positions, halo, orbit, trailEntity, marker });
    state.orbitEntities.push(orbit);
  }

  function buildScene(payload) {
    const ds = state.dataSource;
    ds.entities.removeAll();
    clearSceneLabels();
    state.objects = [];
    state.orbitEntities = [];
    state.tcaCartesian = null;

    addOrbitObject("primary", payload.primary_trajectory, COLORS.primary);
    addOrbitObject("secondary", payload.secondary_trajectory, COLORS.secondary);

    const event = payload.event;
    const primaryTca = cartesianFromKm(event.primary_ecef_km);
    const secondaryTca = cartesianFromKm(event.secondary_ecef_km);
    const midpoint = Cesium.Cartesian3.midpoint(primaryTca, secondaryTca, new Cesium.Cartesian3());
    state.tcaCartesian = midpoint;

    const tcaColor = Cesium.Color.fromCssColorString(COLORS.tca);
    const surfacePoint = Cesium.Ellipsoid.WGS84.scaleToGeodeticSurface(
      midpoint,
      new Cesium.Cartesian3(),
    );
    if (surfacePoint) {
      ds.entities.add({
        name: "TCA ground track pin",
        polyline: {
          positions: [surfacePoint, midpoint],
          width: 1.6,
          arcType: Cesium.ArcType.NONE,
          material: new Cesium.PolylineDashMaterialProperty({
            color: tcaColor.withAlpha(0.7),
            dashLength: 12,
            dashPattern: 0xfff0,
          }),
        },
      });

      // A thin polyline ring (rather than an ellipse graphic) marks the ground footprint in
      // close-up views without adding a filled patch over the imagery.
      const ring = [];
      const latDelta = 0.76;
      const lonDelta = latDelta / Math.max(0.2, Math.cos(Cesium.Math.toRadians(event.tca_geodetic.lat)));
      for (let i = 0; i <= 96; i += 1) {
        const angle = (i / 96) * 2 * Math.PI;
        ring.push(
          Cesium.Cartesian3.fromDegrees(
            event.tca_geodetic.lon + Math.cos(angle) * lonDelta,
            clamp(event.tca_geodetic.lat + Math.sin(angle) * latDelta, -89.5, 89.5),
            3_000,
          ),
        );
      }
      ds.entities.add({
        name: "TCA ground footprint",
        polyline: {
          positions: ring,
          width: 2,
          arcType: Cesium.ArcType.NONE,
          material: tcaColor.withAlpha(0.9),
          distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 12_000_000),
        },
      });
    }

    ds.entities.add({
      name: "Time of closest approach",
      position: midpoint,
      billboard: {
        image: tcaIconDataUri(COLORS.tca),
        width: 24,
        height: 24,
        horizontalOrigin: Cesium.HorizontalOrigin.CENTER,
        verticalOrigin: Cesium.VerticalOrigin.CENTER,
        scaleByDistance: new Cesium.NearFarScalar(2_000_000, 1.45, 70_000_000, 0.9),
      },
    });

    addSceneLabel({
      text: `TCA · ${formatMiss(event.miss_distance_km)} km`,
      variant: "tca",
      position: midpoint,
      offset: { x: 20, y: 0 },
    });
  }

  function clearScene() {
    state.eventSeq += 1;
    state.playback.playing = false;
    state.payload = null;
    state.objects = [];
    state.orbitEntities = [];
    state.tcaCartesian = null;
    clearSceneLabels();
    if (state.dataSource) state.dataSource.entities.removeAll();
    updatePlayButton();
    dom.encounterCard.classList.add("is-hidden");
    dom.playback.classList.add("is-hidden");
  }

  // ---------------------------------------------------------------------------------------------
  // Playback and camera
  // ---------------------------------------------------------------------------------------------

  function findSampleIndex(times, ms) {
    let low = 0;
    let high = times.length - 1;
    while (low < high) {
      const mid = (low + high) >> 1;
      if (times[mid] < ms) low = mid + 1;
      else high = mid;
    }
    if (low > 0 && times[low] > ms) low -= 1;
    return low;
  }

  function sampleTrajectory(object, ms) {
    const times = object.trajectory.times_ms;
    const positions = object.positions;
    const last = times.length - 1;
    const index = findSampleIndex(times, ms);

    if (index >= last || ms <= times[0]) {
      return {
        index: ms <= times[0] ? 0 : last,
        fraction: 0,
        lead: positions[ms <= times[0] ? 0 : last],
      };
    }

    const span = Math.max(1, times[index + 1] - times[index]);
    const fraction = clamp((ms - times[index]) / span, 0, 1);
    const lead = Cesium.Cartesian3.lerp(
      positions[index],
      positions[index + 1],
      fraction,
      new Cesium.Cartesian3(),
    );
    return { index, fraction, lead };
  }

  function applyTime() {
    const pb = state.playback;
    if (!state.payload || !state.viewer) return;
    pb.currentMs = clamp(pb.currentMs, pb.startMs, pb.endMs);

    const span = Math.max(1, pb.endMs - pb.startMs);
    const fraction = (pb.currentMs - pb.startMs) / span;
    dom.timeline.value = String(Math.round(fraction * 1000));
    dom.timeline.style.setProperty("--progress", `${(fraction * 100).toFixed(2)}%`);
    dom.timeline.setAttribute("aria-valuetext", formatDateTime(pb.currentMs));
    dom.clockReadout.textContent = formatClock(pb.currentMs);
    dom.clockDate.textContent = formatClockDate(pb.currentMs);

    state.viewer.clock.currentTime = Cesium.JulianDate.fromDate(new Date(pb.currentMs));

    for (const object of state.objects) {
      const sample = sampleTrajectory(object, pb.currentMs);
      const first = Math.max(0, sample.index + 1 - TRAIL_SAMPLES);
      const trailPositions = object.positions.slice(first, sample.index + 1);
      if (sample.index < object.positions.length - 1 && sample.fraction > 0) {
        trailPositions.push(sample.lead);
      }
      if (trailPositions.length === 1) trailPositions.push(trailPositions[0]);
      object.trailEntity.polyline.positions = trailPositions;
    }
  }

  function updatePlayButton() {
    const playing = state.playback.playing;
    dom.playToggle.classList.toggle("is-playing", playing);
    dom.playToggle.setAttribute("aria-label", playing ? "Pause playback" : "Play playback");
  }

  function setPlaying(playing) {
    state.playback.playing = Boolean(playing);
    state.playback.lastFrameMs = performance.now();
    updatePlayButton();
  }

  function togglePlayback() {
    const pb = state.playback;
    if (!state.payload) return;
    if (pb.playing) {
      setPlaying(false);
      return;
    }
    if (pb.currentMs >= pb.endMs - 50) pb.currentMs = pb.startMs;
    setPlaying(true);
    applyTime();
  }

  function jumpToTca(pause = true) {
    const pb = state.playback;
    if (!state.payload) return;
    if (pause) setPlaying(false);
    pb.currentMs = pb.tcaMs;
    applyTime();
  }

  function restartPlayback({ autoplay = true, frame = false } = {}) {
    const pb = state.playback;
    if (!state.payload) return;
    pb.currentMs = pb.initialMs;
    if (frame) frameOverview(1.1);
    setPlaying(autoplay);
    applyTime();
  }

  function setupPlayback(payload) {
    const pb = state.playback;
    pb.startMs = payload.playback.start_ms;
    pb.endMs = payload.playback.end_ms;
    pb.tcaMs = payload.event.tca_ms;
    pb.initialMs = payload.playback.initial_ms;
    pb.currentMs = pb.initialMs;

    const defaultSpeed = Number(payload.playback.default_multiplier) || 30;
    const exists = Array.from(dom.speedSelect.options).some(
      (option) => Number(option.value) === defaultSpeed,
    );
    if (!exists) {
      const option = document.createElement("option");
      option.value = String(defaultSpeed);
      option.textContent = `${defaultSpeed}×`;
      dom.speedSelect.append(option);
    }
    dom.speedSelect.value = String(defaultSpeed);
    pb.speed = defaultSpeed;
    if (state.viewer) state.viewer.clock.multiplier = pb.speed;

    dom.timelineStart.textContent = formatDateTime(pb.startMs, {
      year: false,
      seconds: false,
    });
    dom.timelineEnd.textContent = formatDateTime(pb.endMs, {
      year: false,
      seconds: false,
    });
    const tickFraction = clamp(
      (pb.tcaMs - pb.startMs) / Math.max(1, pb.endMs - pb.startMs),
      0,
      1,
    );
    dom.tcaTick.style.left = `${(tickFraction * 100).toFixed(2)}%`;
    dom.playback.classList.remove("is-hidden");
  }

  function frameOverview(duration = 1.2) {
    if (!state.viewer || state.orbitEntities.length === 0) return;
    const viewer = state.viewer;
    const flightDuration = duration > 0 ? duration : 0.01;
    try {
      let result;
      if (state.sceneMode === "3D") {
        // A deliberate "over the encounter" view keeps the TCA region visible between the two
        // UI rails; the global orbit tracks then extend naturally beyond the limbs.
        const geo = state.payload?.event?.tca_geodetic;
        const lon = geo ? geo.lon : 100;
        const lat = geo ? clamp(geo.lat, -58, 58) : 32;
        result = viewer.camera.flyTo({
          destination: Cesium.Cartesian3.fromDegrees(lon, lat, 23_000_000),
          orientation: {
            heading: 0,
            pitch: -Cesium.Math.PI_OVER_TWO,
            roll: 0,
          },
          duration: flightDuration,
        });
      } else {
        // 2D map: frame a regional map centred on the encounter. The latitude window puts the
        // TCA about 40% down from the top (shifted toward the pole when needed) so the marker
        // and its labels stay clear of the playback bar and the top hint.
        const geo = state.payload?.event?.tca_geodetic;
        const lon = geo ? geo.lon : 0;
        const tcaLat = geo ? geo.lat : 0;
        const latSpan = 135;
        const lonHalf = 108;
        let north = tcaLat + latSpan * 0.4;
        let south = north - latSpan;
        if (north > 89) {
          south -= north - 89;
          north = 89;
        }
        if (south < -89) {
          north += -89 - south;
          south = -89;
        }
        result = viewer.camera.flyTo({
          destination: Cesium.Rectangle.fromDegrees(lon - lonHalf, south, lon + lonHalf, north),
          duration: flightDuration,
        });
      }
      if (result && typeof result.catch === "function") result.catch(() => {});
    } catch (error) {
      console.warn("Overview camera flight failed.", error);
    }
  }

  function frameCloseup() {
    if (!state.viewer || !state.payload || !state.tcaCartesian) return;
    const options = { duration: 1.15 };
    if (state.sceneMode === "3D") {
      options.offset = new Cesium.HeadingPitchRange(
        0.25,
        Cesium.Math.toRadians(-55),
        2_300_000,
      );
    }
    state.viewer.camera.flyToBoundingSphere(
      new Cesium.BoundingSphere(state.tcaCartesian, 150_000),
      options,
    );
  }

  function setSceneMode(mode) {
    if (!state.viewer || mode === state.sceneMode) return;
    const viewer = state.viewer;
    state.sceneMode = mode;
    dom.mode3d.classList.toggle("is-active", mode === "3D");
    dom.mode2d.classList.toggle("is-active", mode === "2D");
    dom.mode3d.setAttribute("aria-pressed", String(mode === "3D"));
    dom.mode2d.setAttribute("aria-pressed", String(mode === "2D"));
    dom.viewHint.textContent =
      mode === "2D"
        ? "Drag to pan · scroll to zoom · 2D map projection"
        : "Drag to orbit · scroll to zoom · right-drag to tilt";
    dom.viewHint.classList.remove("is-hidden");
    window.setTimeout(() => dom.viewHint.classList.add("is-hidden"), 5000);

    if (state.morphRemover) {
      state.morphRemover();
      state.morphRemover = null;
    }
    window.clearTimeout(state.morphTimer);
    state.morphTimer = 0;
    const onMorphComplete = () => {
      if (state.morphRemover) {
        state.morphRemover();
        state.morphRemover = null;
      }
      if (!state.payload) return;
      // Rebuild the Cesium primitives just after the morph has settled so trails, markers and the
      // TCA footprint are regenerated for the new projection, then reframe the camera. The HTML
      // label overlay re-projects every frame and needs no rebuild.
      state.morphTimer = window.setTimeout(() => {
        state.morphTimer = 0;
        if (!state.payload) return;
        buildScene(state.payload);
        applyTime();
        frameOverview(1.0);
      }, 50);
    };
    state.morphRemover = viewer.scene.morphComplete.addEventListener(onMorphComplete);

    try {
      if (mode === "2D") viewer.scene.morphTo2D(0.8);
      else viewer.scene.morphTo3D(0.8);
    } catch (error) {
      console.warn("Scene morph failed; completing immediately.", error);
      viewer.scene.completeMorph();
      onMorphComplete();
    }
  }

  function showEncounter(payload) {
    const event = payload.event;
    dom.encSeverity.className = `severity-pill sev-${event.severity}`;
    dom.encSeverity.textContent = event.severity.toUpperCase();
    dom.encTag.textContent = event.scenario === "demo" ? "HISTORICAL REPLAY" : "LIVE SCREENING";
    dom.encTitle.textContent = `${event.primary.name} × ${event.secondary.name}`;
    setMetric(dom.encMiss, formatMiss(event.miss_distance_km), "km");
    setMetric(dom.encRel, event.relative_speed_km_s.toFixed(3), "km/s");
    dom.encTca.textContent = formatDateTime(event.tca_ms, { millis: true });
    dom.encLocation.textContent =
      `${formatHemisphere(event.tca_geodetic.lat, "N", "S")} · ` +
      `${formatHemisphere(event.tca_geodetic.lon, "E", "W")} · ` +
      `${event.tca_geodetic.alt_km.toFixed(1)} km altitude`;
    dom.legendPrimary.textContent = event.primary.name;
    dom.legendSecondary.textContent = event.secondary.name;
    dom.legendPrimary.title = event.primary.name;
    dom.legendSecondary.title = event.secondary.name;
    dom.encounterCard.classList.remove("is-hidden");
  }

  function loadEventPayload(payload, { autoplay = true, frame = true } = {}) {
    state.eventSeq += 1;
    state.payload = payload;
    buildScene(payload);
    showEncounter(payload);
    setupPlayback(payload);
    setPlaying(autoplay);
    applyTime();
    if (frame) frameOverview(1.15);
  }

  // ---------------------------------------------------------------------------------------------
  // Results list and event loading
  // ---------------------------------------------------------------------------------------------

  const EMPTY_ICON = `
    <svg viewBox="0 0 32 32" width="28" height="28" fill="none" aria-hidden="true">
      <circle cx="16" cy="16" r="11.5" stroke="currentColor" stroke-width="1.5" stroke-dasharray="3 4"/>
      <circle cx="16" cy="16" r="3" fill="currentColor" opacity=".55"/>
      <path d="M16 2.5v5M16 24.5v5M2.5 16h5M24.5 16h5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
    </svg>`;

  function showEmptyState(title, message) {
    const wrapper = document.createElement("div");
    wrapper.className = "empty-state";
    wrapper.innerHTML = `${EMPTY_ICON}<strong></strong><span></span>`;
    wrapper.querySelector("strong").textContent = title;
    wrapper.querySelector("span").textContent = message;
    dom.results.replaceChildren(wrapper);
  }

  function showLiveEmptyPrompt() {
    dom.resultsTitle.textContent = "Close approaches";
    dom.resultsCount.textContent = "0 events";
    dom.resultsMeta.textContent = "";
    dom.resultsMeta.title = "";
    showEmptyState(
      "No live screening yet",
      "Pick a primary object, choose a look-ahead window, then screen the active catalog for close approaches.",
    );
  }

  function showResultsLoading(message) {
    const wrapper = document.createElement("div");
    wrapper.className = "results-loading";
    const spinner = document.createElement("span");
    spinner.className = "mini-spinner";
    spinner.setAttribute("aria-hidden", "true");
    const label = document.createElement("span");
    label.textContent = message;
    wrapper.append(spinner, label);
    dom.results.replaceChildren(wrapper);
  }

  function makeResultCard(event, selected, onSelect) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = `result-card sev-${event.severity}${selected ? " is-selected" : ""}`;
    card.dataset.eventId = event.id;
    card.setAttribute("aria-pressed", String(selected));
    card.title = `${event.primary.name} × ${event.secondary.name}`;
    card.setAttribute(
      "aria-label",
      `${event.primary.name} and ${event.secondary.name}: miss distance ` +
        `${formatMiss(event.miss_distance_km)} kilometres at ${formatDateTime(event.tca_ms)}`,
    );

    const top = document.createElement("div");
    top.className = "result-top";
    const dot = document.createElement("span");
    dot.className = "sev-dot";
    dot.setAttribute("aria-hidden", "true");
    const names = document.createElement("span");
    names.className = "result-names";
    names.textContent = `${event.primary.name} × ${event.secondary.name}`;
    const miss = document.createElement("span");
    miss.className = "result-miss";
    miss.textContent = `${formatMiss(event.miss_distance_km)} km`;
    top.append(dot, names, miss);

    const bottom = document.createElement("div");
    bottom.className = "result-bottom";
    const when = document.createElement("span");
    when.textContent = formatDateTime(event.tca_ms, { year: false, seconds: true });
    const relative = document.createElement("span");
    relative.className = "rel";
    relative.textContent = `Δv ${event.relative_speed_km_s.toFixed(2)} km/s`;
    bottom.append(when, relative);

    card.append(top, bottom);
    card.addEventListener("click", onSelect);
    return card;
  }

  function renderDemoResults() {
    if (!state.demoPayload) return;
    dom.resultsTitle.textContent = "Historical encounter";
    dom.resultsTitle.title = "Historical encounter";
    dom.resultsCount.textContent = "1 event";
    dom.resultsMeta.textContent = "SGP4 replay · archived TLEs · screening-grade only";
    dom.resultsMeta.title = "";
    dom.results.replaceChildren(
      makeResultCard(state.demoPayload.event, true, () => {
        if (state.mode === "demo") playDemo();
      }),
    );
  }

  function liveQuerySummary() {
    const query = state.liveResult?.meta;
    if (!query) return "";
    const windowHours = Math.max(
      1,
      Math.round((query.window_end_ms - query.window_start_ms) / 3_600_000),
    );
    return `${windowHours} h · gate ${query.threshold_km} km`;
  }

  function refreshLiveMeta() {
    if (state.mode !== "live" || !state.liveResult) return;
    const result = state.liveResult;
    const meta = result.meta;
    const truncated = result.events.length < result.total_events;
    const prefix = truncated ? `top ${result.events.length} of ${result.total_events} · ` : "";
    const seconds = (meta.computation_ms / 1000).toFixed(1);
    const stale = meta.catalog_stale ? " · cached catalog" : "";
    dom.resultsMeta.textContent =
      `${prefix}${integer(meta.catalog_size)} objects · ${liveQuerySummary()} · ` +
      `${seconds} s${stale}`;
    dom.resultsMeta.title = Array.isArray(meta.warnings) ? meta.warnings.join("\n") : "";
  }

  function renderLiveResults() {
    const result = state.liveResult;
    if (!result) return;
    const primaryName =
      state.liveQuery?.primaryName || result.events[0]?.primary.name || "Primary object";
    dom.resultsTitle.textContent = `${primaryName} · close approaches`;
    dom.resultsTitle.title = `${primaryName} · close approaches`;
    dom.resultsCount.textContent = `${result.total_events} ${
      result.total_events === 1 ? "event" : "events"
    }`;
    refreshLiveMeta();

    if (result.events.length === 0) {
      const meta = result.meta;
      const windowHours = Math.max(
        1,
        Math.round((meta.window_end_ms - meta.window_start_ms) / 3_600_000),
      );
      showEmptyState(
        "No close approaches in this window",
        `Nothing came within ${meta.threshold_km} km of ${primaryName} over ${windowHours} hours. ` +
          "Try a wider search radius or a longer look-ahead window.",
      );
      return;
    }

    const fragment = document.createDocumentFragment();
    for (const event of result.events) {
      const selected = event.id === state.liveSelectedEventId;
      fragment.append(
        makeResultCard(event, selected, () => {
          if (state.mode === "live") selectLiveEvent(event, { autoplay: true });
        }),
      );
    }
    dom.results.replaceChildren(fragment);
  }

  async function loadDemo({ autoplay = false, frame = true } = {}) {
    const response = await fetch("/api/demo", { headers: { Accept: "application/json" } });
    const data = await readJson(response);
    if (!response.ok) {
      throw new Error(apiErrorMessage(data, `Could not load the historical replay (${response.status}).`));
    }
    state.demoPayload = data;
    renderDemoResults();
    loadEventPayload(data, { autoplay, frame });
  }

  async function playDemo() {
    if (state.mode !== "demo") return;
    renderDemoResults();
    if (!state.demoPayload) {
      try {
        await loadDemo({ autoplay: true });
      } catch (error) {
        showToast(error.message || "Could not load the historical replay.");
      }
      return;
    }
    if (state.payload && state.payload.event.id === state.demoPayload.event.id) {
      restartPlayback({ autoplay: true, frame: true });
    } else {
      loadEventPayload(state.demoPayload, { autoplay: true, frame: true });
    }
  }

  async function selectLiveEvent(event, { autoplay = true, force = false } = {}) {
    if (state.mode !== "live") return;
    state.liveSelectedEventId = event.id;

    if (!force && state.payload && state.payload.event.id === event.id) {
      if (autoplay) restartPlayback({ autoplay: true, frame: true });
      return;
    }

    renderLiveResults();
    const cached = state.livePayloadCache.get(event.id);
    if (cached) {
      loadEventPayload(cached, { autoplay, frame: true });
      refreshLiveMeta();
      return;
    }

    const token = ++state.eventSeq;
    dom.resultsMeta.textContent = `Loading trajectory for ${event.secondary.name}…`;
    try {
      const response = await fetch(`/api/events/${encodeURIComponent(event.id)}`, {
        headers: { Accept: "application/json" },
      });
      const data = await readJson(response);
      if (!response.ok) {
        throw new Error(apiErrorMessage(data, `Could not load event ${event.id} (${response.status}).`));
      }
      if (token !== state.eventSeq || state.mode !== "live") return;
      state.livePayloadCache.set(event.id, data);
      loadEventPayload(data, { autoplay, frame: true });
      refreshLiveMeta();
    } catch (error) {
      if (token !== state.eventSeq) return;
      refreshLiveMeta();
      showToast(error.message || "Could not load the selected event.");
    }
  }

  // ---------------------------------------------------------------------------------------------
  // Live catalog picker
  // ---------------------------------------------------------------------------------------------

  function setCatalogStatus(kind, text, { retryable = false } = {}) {
    dom.catalogDot.className = `status-dot${kind ? ` ${kind}` : ""}`;
    dom.catalogStatusText.textContent = text;
    dom.catalogStatus.classList.toggle("is-retryable", retryable);
    if (retryable) {
      dom.catalogStatus.setAttribute("role", "button");
      dom.catalogStatus.tabIndex = 0;
      dom.catalogStatus.setAttribute("aria-label", `${text} Retry loading the catalog.`);
    } else {
      dom.catalogStatus.removeAttribute("role");
      dom.catalogStatus.removeAttribute("tabindex");
      dom.catalogStatus.removeAttribute("aria-label");
    }
  }

  function updateScreenButton() {
    const busy = state.screenInFlight;
    dom.screenBtn.disabled =
      busy || state.catalogLoading || !state.catalog || !state.selectedCatalogItem;
    dom.screenBtn.classList.toggle("is-loading", busy);
    dom.screenBtn.setAttribute("aria-busy", String(busy));
    const label = dom.screenBtn.querySelector(".btn-label");
    if (label) {
      label.textContent = busy ? "Screening active catalog…" : "Screen active catalog";
    }
  }

  function defaultCatalogHint() {
    if (!state.catalog) return "CelesTrak active catalog is fetched on first use and cached for two hours.";
    return `Search by name or NORAD ID. ${integer(state.catalog.count)} active objects available.`;
  }

  async function loadCatalog() {
    if (state.catalogLoading || state.catalogLoaded) return;
    state.catalogLoading = true;
    state.catalogError = null;
    state.catalog = null;
    state.selectedCatalogItem = null;
    dom.satSearch.value = "";
    dom.satSearch.disabled = true;
    dom.satSearch.placeholder = "Loading catalog…";
    dom.satSearch.setAttribute("aria-busy", "true");
    dom.satHint.classList.remove("is-error");
    dom.satHint.textContent = "Fetching the CelesTrak active catalog (cached for two hours)…";
    setCatalogStatus("loading", "Loading CelesTrak active catalog…");
    hideSuggestions();
    updateScreenButton();

    try {
      const response = await fetch("/api/catalog", { headers: { Accept: "application/json" } });
      const data = await readJson(response);
      if (!response.ok) {
        throw new Error(apiErrorMessage(data, `Catalog unavailable (${response.status}).`));
      }
      if (!Array.isArray(data.items) || data.items.length === 0) {
        throw new Error("CelesTrak returned an empty catalog.");
      }

      state.catalog = data;
      state.catalogLoaded = true;
      dom.satSearch.disabled = false;
      dom.satSearch.removeAttribute("aria-busy");
      dom.satSearch.placeholder = "Search name or NORAD ID…";
      dom.satHint.classList.remove("is-error");
      dom.satHint.textContent = defaultCatalogHint();

      const fetchedMs = Date.parse(data.fetched_at);
      const fetched = Number.isFinite(fetchedMs)
        ? formatDateTime(fetchedMs, {
            seconds: false,
            year: new Date(fetchedMs).getUTCFullYear() !== new Date().getUTCFullYear(),
          })
        : data.fetched_at;
      if (data.stale) {
        setCatalogStatus(
          "warn",
          `Cached catalog in use · ${integer(data.count)} objects · fetched ${fetched}`,
        );
      } else {
        setCatalogStatus(
          "",
          `${integer(data.count)} objects · fetched ${fetched} · cached 2 h`,
        );
      }
    } catch (error) {
      state.catalogError = error.message || "Catalog unavailable.";
      state.catalogLoaded = false;
      state.catalog = null;
      dom.satSearch.disabled = true;
      dom.satSearch.removeAttribute("aria-busy");
      dom.satSearch.placeholder = "Catalog unavailable";
      dom.satHint.classList.add("is-error");
      dom.satHint.textContent =
        "Live screening is temporarily unavailable. The historical replay still works.";
      setCatalogStatus("error", `${state.catalogError} Click to retry.`, { retryable: true });
      showToast(state.catalogError);
    } finally {
      state.catalogLoading = false;
      state.catalogLoaded = Boolean(state.catalog);
      updateScreenButton();
    }
  }

  function ensureCatalog() {
    if (!state.catalogLoaded && !state.catalogLoading) loadCatalog();
  }

  function filterCatalog(query) {
    const items = state.catalog?.items || [];
    const needle = query.trim().toLowerCase();
    if (!needle) return items.slice(0, SUGGESTION_LIMIT);

    const ranked = [];
    for (const item of items) {
      const name = String(item.name).toLowerCase();
      const id = String(item.norad_id);
      let rank = -1;
      if (name.startsWith(needle)) rank = 0;
      else if (id.startsWith(needle)) rank = 1;
      else if (name.includes(needle)) rank = 2;
      else if (id.includes(needle)) rank = 3;
      if (rank >= 0) ranked.push({ item, rank });
    }
    ranked.sort((a, b) => a.rank - b.rank || a.item.name.localeCompare(b.item.name));
    return ranked.slice(0, SUGGESTION_LIMIT).map((entry) => entry.item);
  }

  function updateActiveSuggestion(scroll = true) {
    const buttons = dom.satSuggestions.querySelectorAll(".suggestion");
    buttons.forEach((button, index) => {
      const active = index === state.activeSuggestion;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-selected", String(active));
    });
    const activeButton = buttons[state.activeSuggestion];
    if (activeButton) {
      dom.satSearch.setAttribute("aria-activedescendant", activeButton.id);
      if (scroll) activeButton.scrollIntoView({ block: "nearest" });
    } else {
      dom.satSearch.removeAttribute("aria-activedescendant");
    }
  }

  function hideSuggestions() {
    state.suggestions = [];
    state.activeSuggestion = -1;
    dom.satSuggestions.classList.add("is-hidden");
    dom.satSuggestions.replaceChildren();
    dom.satSearch.setAttribute("aria-expanded", "false");
    dom.satSearch.removeAttribute("aria-activedescendant");
  }

  function renderSuggestions() {
    dom.satSuggestions.replaceChildren();
    if (state.suggestions.length === 0) {
      const empty = document.createElement("div");
      empty.className = "suggestions-empty";
      empty.textContent = "No matching active objects";
      dom.satSuggestions.append(empty);
    } else {
      state.suggestions.forEach((item, index) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "suggestion";
        button.id = `sat-suggestion-${index}`;
        button.dataset.index = String(index);
        button.setAttribute("role", "option");
        button.setAttribute("aria-selected", String(index === state.activeSuggestion));
        const name = document.createElement("span");
        name.className = "suggestion-name";
        name.textContent = item.name;
        const id = document.createElement("span");
        id.className = "suggestion-id";
        id.textContent = `NORAD ${item.norad_id}`;
        button.append(name, id);
        dom.satSuggestions.append(button);
      });
    }
    dom.satSuggestions.classList.remove("is-hidden");
    dom.satSearch.setAttribute("aria-expanded", "true");
    updateActiveSuggestion(false);
  }

  function handleSearchInput() {
    if (state.selectedCatalogItem) {
      state.selectedCatalogItem = null;
      updateScreenButton();
    }
    dom.satHint.classList.remove("is-error");
    if (!state.catalog) return;
    dom.satHint.textContent = defaultCatalogHint();
    state.suggestions = filterCatalog(dom.satSearch.value);
    state.activeSuggestion = state.suggestions.length ? 0 : -1;
    renderSuggestions();
  }

  function chooseSuggestion(index) {
    const item = state.suggestions[index];
    if (!item) return;
    state.selectedCatalogItem = item;
    dom.satSearch.value = `${item.name} · ${item.norad_id}`;
    dom.satHint.classList.remove("is-error");
    dom.satHint.textContent = `Ready to screen ${item.name} against the active catalog.`;
    hideSuggestions();
    updateScreenButton();
  }

  async function screenCatalog() {
    const selected = state.selectedCatalogItem;
    if (!selected || state.screenInFlight || !state.catalog) return;

    const windowHours = Number(dom.windowHours.value);
    const thresholdKm = Number(dom.thresholdKm.value);
    state.screenInFlight = true;
    updateScreenButton();
    hideSuggestions();
    dom.resultsTitle.textContent = "Screening active catalog";
    dom.resultsTitle.title = "";
    dom.resultsCount.textContent = "…";
    dom.resultsMeta.textContent =
      `${selected.name} · next ${windowHours} h · gate ${thresholdKm} km`;
    dom.resultsMeta.title = "";
    showResultsLoading(
      `Propagating and comparing ${integer(state.catalog.count)} active objects…`,
    );

    try {
      const response = await fetch("/api/screen", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({
          primary_norad_id: selected.norad_id,
          window_hours: windowHours,
          threshold_km: thresholdKm,
        }),
      });
      const data = await readJson(response);
      if (!response.ok) {
        throw new Error(apiErrorMessage(data, `Screening failed (${response.status}).`));
      }

      state.liveResult = data;
      state.liveQuery = {
        primaryName: selected.name,
        noradId: selected.norad_id,
        windowHours,
        thresholdKm,
      };
      state.liveSelectedEventId = data.events[0]?.id ?? null;
      state.livePayloadCache.clear();
      if (state.mode !== "live") return;

      if (data.events.length === 0) {
        renderLiveResults();
        clearScene();
        return;
      }
      await selectLiveEvent(data.events[0], { autoplay: true, force: true });
    } catch (error) {
      showToast(error.message || "Screening failed. Please try again.");
      if (state.mode === "live") {
        if (state.liveResult) renderLiveResults();
        else showLiveEmptyPrompt();
      }
    } finally {
      state.screenInFlight = false;
      updateScreenButton();
    }
  }

  // ---------------------------------------------------------------------------------------------
  // Mode switching, UI bindings, and startup
  // ---------------------------------------------------------------------------------------------

  async function activateMode(mode) {
    if (mode === state.mode) {
      if (mode === "demo") playDemo();
      else if (state.catalogError && !state.catalogLoading) loadCatalog();
      return;
    }

    state.mode = mode;
    dom.tabDemo.classList.toggle("is-active", mode === "demo");
    dom.tabLive.classList.toggle("is-active", mode === "live");
    dom.tabDemo.setAttribute("aria-selected", String(mode === "demo"));
    dom.tabLive.setAttribute("aria-selected", String(mode === "live"));
    dom.demoPanel.classList.toggle("is-hidden", mode !== "demo");
    dom.livePanel.classList.toggle("is-hidden", mode !== "live");
    hideSuggestions();

    if (mode === "demo") {
      renderDemoResults();
      if (state.demoPayload) {
        loadEventPayload(state.demoPayload, { autoplay: true, frame: true });
      } else {
        try {
          await loadDemo({ autoplay: true, frame: true });
        } catch (error) {
          showToast(error.message || "Could not load the historical replay.");
          clearScene();
        }
      }
      return;
    }

    ensureCatalog();
    if (state.liveResult) {
      renderLiveResults();
      if (state.liveResult.events.length === 0) {
        clearScene();
        return;
      }
      const event =
        state.liveResult.events.find((item) => item.id === state.liveSelectedEventId) ||
        state.liveResult.events[0];
      state.liveSelectedEventId = event.id;
      await selectLiveEvent(event, {
        autoplay: true,
        force: !state.payload || state.payload.event.id !== event.id,
      });
    } else {
      showLiveEmptyPrompt();
      clearScene();
    }
  }

  function bindUi() {
    dom.tabDemo.addEventListener("click", () => activateMode("demo"));
    dom.tabLive.addEventListener("click", () => activateMode("live"));

    dom.replayDemoBtn.addEventListener("click", () => {
      if (state.mode === "demo") playDemo();
      else activateMode("demo");
    });

    dom.mode3d.addEventListener("click", () => setSceneMode("3D"));
    dom.mode2d.addEventListener("click", () => setSceneMode("2D"));

    dom.viewOverview.addEventListener("click", () => frameOverview(1.15));
    dom.viewCloseup.addEventListener("click", () => {
      if (!state.payload) return;
      jumpToTca(true);
      frameCloseup();
    });

    dom.playToggle.addEventListener("click", togglePlayback);
    dom.jumpTca.addEventListener("click", () => jumpToTca(true));

    dom.timeline.addEventListener("input", () => {
      const pb = state.playback;
      if (!state.payload) return;
      setPlaying(false);
      const fraction = clamp(Number(dom.timeline.value) / 1000, 0, 1);
      pb.currentMs = pb.startMs + fraction * (pb.endMs - pb.startMs);
      applyTime();
    });

    dom.speedSelect.addEventListener("change", () => {
      const pb = state.playback;
      pb.speed = Number(dom.speedSelect.value) || 30;
      pb.lastFrameMs = performance.now();
      if (state.viewer) state.viewer.clock.multiplier = pb.speed;
    });

    document.addEventListener("keydown", (event) => {
      if (event.code !== "Space" || event.repeat || !state.payload) return;
      const target = event.target;
      const tag = target && target.tagName;
      if (
        tag === "INPUT" ||
        tag === "SELECT" ||
        tag === "TEXTAREA" ||
        tag === "BUTTON" ||
        (target && target.isContentEditable)
      ) {
        return;
      }
      event.preventDefault();
      togglePlayback();
    });

    // Catalog search combobox
    dom.satSearch.addEventListener("input", handleSearchInput);
    dom.satSearch.addEventListener("focus", () => {
      if (state.catalog && !state.selectedCatalogItem) handleSearchInput();
    });
    dom.satSearch.addEventListener("click", () => {
      if (state.catalog && !state.selectedCatalogItem && state.suggestions.length === 0) {
        handleSearchInput();
      }
    });
    dom.satSearch.addEventListener("keydown", (event) => {
      if (dom.satSuggestions.classList.contains("is-hidden")) return;
      if (event.key === "ArrowDown") {
        event.preventDefault();
        if (!state.suggestions.length) return;
        state.activeSuggestion = (state.activeSuggestion + 1) % state.suggestions.length;
        updateActiveSuggestion();
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        if (!state.suggestions.length) return;
        state.activeSuggestion =
          (state.activeSuggestion - 1 + state.suggestions.length) % state.suggestions.length;
        updateActiveSuggestion();
      } else if (event.key === "Enter" && state.suggestions.length) {
        event.preventDefault();
        chooseSuggestion(Math.max(0, state.activeSuggestion));
      } else if (event.key === "Escape") {
        event.preventDefault();
        hideSuggestions();
      } else if (event.key === "Tab") {
        hideSuggestions();
      }
    });
    dom.satSearch.addEventListener("blur", () => {
      window.setTimeout(() => {
        if (document.activeElement !== dom.satSearch) hideSuggestions();
      }, 120);
    });
    dom.satSuggestions.addEventListener("pointerdown", (event) => event.preventDefault());
    dom.satSuggestions.addEventListener("click", (event) => {
      const button = event.target.closest(".suggestion");
      if (!button) return;
      chooseSuggestion(Number(button.dataset.index));
    });

    dom.screenForm.addEventListener("submit", (event) => {
      event.preventDefault();
      screenCatalog();
    });

    dom.catalogStatus.addEventListener("click", () => {
      if (state.catalogError && !state.catalogLoading) loadCatalog();
    });
    dom.catalogStatus.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      if (!state.catalogError || state.catalogLoading) return;
      event.preventDefault();
      loadCatalog();
    });
  }

  function frameLoop(now) {
    window.requestAnimationFrame(frameLoop);
    const pb = state.playback;
    if (!pb.playing || !state.payload) {
      pb.lastFrameMs = now;
      return;
    }
    // Cap dt so returning to a background tab never teleports the simulation.
    const dt = clamp((now - pb.lastFrameMs) / 1000, 0, 0.1);
    pb.lastFrameMs = now;
    pb.currentMs += dt * 1000 * pb.speed;
    if (pb.currentMs >= pb.endMs) {
      pb.currentMs = pb.endMs;
      setPlaying(false);
    }
    applyTime();
  }

  async function init() {
    bindUi();
    try {
      await initViewer();
      setBootStatus("Propagating orbital trajectories…");
      await loadDemo({ autoplay: false, frame: false });
      frameOverview(0);
      applyTime();
      setBootStatus("Ready");
      setPlaying(true);
      window.requestAnimationFrame(() => dom.bootOverlay.classList.add("is-done"));
    } catch (error) {
      console.error(error);
      dom.bootStatus.textContent =
        error.message || "The application could not start. Check the server logs and refresh.";
      dom.bootStatus.classList.add("is-error");
      const bar = dom.bootOverlay.querySelector(".boot-bar");
      if (bar) bar.style.display = "none";
      return;
    }
    window.requestAnimationFrame(frameLoop);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
