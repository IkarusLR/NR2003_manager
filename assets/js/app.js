    let currentGameData = null;
    let currentPlayerInfo = {};
    let currentSeasonName = '';
    let currentSeasonDetails = null;
    let clearDataSeasons = [];
    let clearDataSeasonRacesName = '';
    let currentSeriesData = null;
    let showDriverImages = false;
    let loadedRaceData = null;
    let currentSessionIndex = 0;
    let driverNameMap = { by_num_and_short: {}, by_short: {}, by_num: {} };
    let driverManufacturerMap = { by_num_and_short: {}, by_short: {}, by_num: {} };
    let driverHistoryItems = [];
    let driverHistoryIndex = -1;

    const MANUFACTURER_IMAGES = {
      Chevrolet: 'img/chev_mnf.png',
      Dodge: 'img/dodge_mnf.png',
      Ford: 'img/ford_mnf.png',
      Pontiac: 'img/pontiac_mnf.png',
    };

    const CAR_MAKE_MANUFACTURERS = {
      '0': 'Chevrolet',
      '1': 'Dodge',
      '2': 'Ford',
      '3': 'Pontiac',
    };

    function setText(id, value) {
      const el = document.getElementById(id);
      if (el) el.textContent = value;
    }

    let assignQueue = [];
    let currentAssignItem = null;

    function queueEventAssignment(items) {
      if (!items || !items.length || !currentSeriesData || !currentSeriesData.tracks.length) return;
      assignQueue = [...items];
      openNextEventAssignModal();
    }

    function openNextEventAssignModal() {
      if (!assignQueue.length) {
        currentAssignItem = null;
        document.getElementById('eventAssignModal').classList.remove('open');
        return;
      }

      currentAssignItem = assignQueue.shift();
      const htmlTrack = (currentAssignItem.track || '').trim();
      const htmlTrackLow = htmlTrack.toLowerCase();

      const completedEvents = new Set(
        (currentSeasonDetails?.races || [])
          .map(r => r.event_id)
          .filter(Boolean)
      );

      // Tenta casar meta.track com track_name do track.ini
      const allTracks = currentSeriesData.tracks || [];
      let matches = allTracks.filter(ev =>
        htmlTrackLow && (ev.track_name || '').trim().toLowerCase() === htmlTrackLow
      );

      // Fallback: se não achar exatamente igual, mostra todos os eventos do calendário
      const exactMatch = matches.length > 0;
      if (!exactMatch) matches = allTracks;

      const infoEl = document.getElementById('eventModalInfo');
      if (infoEl) {
        infoEl.textContent = exactMatch
          ? `${currentAssignItem.filename} — ${htmlTrack} (${currentAssignItem.date})`
          : `${currentAssignItem.filename} — ${htmlTrack || '-'} (${t('event_no_exact_match', 'nenhuma pista exata encontrada; selecione manualmente')})`;
      }

      const sel = document.getElementById('eventAssignSelect');
      sel.innerHTML = '';
      for (const ev of matches) {
        const done = completedEvents.has(ev.event);
        const opt = document.createElement('option');
        opt.value = ev.event;
        const doneTag = done ? ` [${t('status_completed', 'Corrido')}]` : '';
        opt.textContent = `${formatMonthDayByLang(ev.month, ev.day)} — ${ev.name} (${ev.track_name || ev.track_dir})${doneTag}`;
        sel.appendChild(opt);
      }

      // Pré-seleciona automaticamente o primeiro evento ainda não corrido
      const firstPending = matches.find(ev => !completedEvents.has(ev.event));
      if (firstPending) sel.value = firstPending.event;

      document.getElementById('eventAssignModal').classList.add('open');
    }

    function openExternalLink(event, url) {
      event.preventDefault();
      if (window.pywebview?.api?.open_url) {
        window.pywebview.api.open_url(url);
      }
    }

    async function confirmAssignEvent() {
      if (!currentAssignItem || !currentSeasonName) return;
      const eventId = document.getElementById('eventAssignSelect').value;
      const details = await window.pywebview.api.assign_race_event(
        currentSeasonName,
        currentAssignItem.filename,
        eventId
      );
      if (details && (details.error || details.error_code)) {
        showAlert(getErrorText(details));
        return;
      }
      if (details && !details.error) {
        currentSeasonDetails = details;
        renderSeriesData(currentSeriesData, false);
        renderChampionship(details);
      }
      openNextEventAssignModal();
    }

    function skipAssignEvent() {
      openNextEventAssignModal();
    }

    function formatDurationHM(totalSeconds) {
      const sec = Math.max(0, Math.round(Number(totalSeconds) || 0));
      const h = Math.floor(sec / 3600);
      const m = Math.floor((sec % 3600) / 60);
      const s = sec % 60;
      return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    }

    async function checkPendingTelemetryAndImport() {
      if (!currentSeasonName) return;

      const res = await window.pywebview.api.get_pending_telemetry_runs();
      const runs = res?.runs || [];
      if (!runs.length) return;

      // Pega a corrida mais recente que ainda não foi importada
      const latest = runs[runs.length - 1];
      const imported = await window.pywebview.api.import_race_from_telemetry(
        currentSeasonName,
        latest.id
      );
      if (!imported) return;
      if (imported.error || imported.error_code) {
        showAlert(getErrorText(imported));
        return;
      }
      if (imported.warning) showAlert(getErrorText(imported.warning));

      await refreshSeasons(currentSeasonName);
      if (imported.imported && imported.imported.length) {
        document.getElementById('importedRaceSelect').value = imported.imported[0];
        await onImportedRaceSelect();
      }
      switchTab('championship');
      queueEventAssignment(imported.imported_items);
    }

    let pendingLaunchEvent = null;

    function getNextPendingCalendarEvent() {
      const tracks = currentSeriesData?.tracks || [];
      if (!currentSeasonName || !tracks.length) return null;
      const completedSet = new Set(
        (currentSeasonDetails?.races || [])
          .map(r => r.event_id)
          .filter(Boolean)
      );
      const nextEv = tracks.find(ev => !completedSet.has(ev.event));
      if (!nextEv || !nextEv.track_dir) return null;
      return nextEv;
    }

    function launchGame() {
      const nextEv = getNextPendingCalendarEvent();
      if (nextEv) {
        pendingLaunchEvent = nextEv;
        document.getElementById('launchHistoricalWeather').checked = true;
        const trackName = nextEv.db_track || nextEv.track_name || nextEv.track_dir || '-';
        const eventName = nextEv.name || '-';
        const msgEl = document.getElementById('launchIsolateMessage');
        if (msgEl) {
          const eventHtml = `<span class="launch-isolate-event">${escapeHtml(eventName)}</span>`;
          const trackHtml = `<span class="launch-isolate-track">${escapeHtml(trackName)}</span>`;
          msgEl.innerHTML = tf(
            'launch_isolate_confirm',
            { track: trackHtml, event: eventHtml },
            'Quer realmente correr {event} ({track})? Ocultar outras pistas temporariamente.'
          );
        }
        document.getElementById('launchIsolateModal').classList.add('open');
        return;
      }
      startGame(false, '', currentSeasonName, '');
    }

    function cancelLaunchIsolate() {
      pendingLaunchEvent = null;
      document.getElementById('launchIsolateModal').classList.remove('open');
    }

    async function confirmLaunchChoice(isolate) {
      const ev = pendingLaunchEvent;
      pendingLaunchEvent = null;
      document.getElementById('launchIsolateModal').classList.remove('open');
      if (!ev) {
        await startGame(false, '', currentSeasonName, '');
        return;
      }
      await startGame(
        Boolean(isolate),
        ev.track_dir || '',
        currentSeasonName,
        ev.event || '',
        document.getElementById('launchHistoricalWeather').checked
      );
    }

    async function startGame(isolateTrack = false, targetTrackDir = '', seasonName = '', eventId = '', historicalWeather = false) {
      const btn = document.getElementById('btnLaunchGame');
      const res = await window.pywebview.api.launch_game(
        Boolean(isolateTrack),
        targetTrackDir || '',
        seasonName || '',
        eventId || '',
        Boolean(historicalWeather)
      );
      if (!res) return;
      if (res.error || res.error_code) {
        showAlert(getErrorText(res));
        return;
      }
      if (res.warning) showAlert(getErrorText(res.warning));
      if (btn) {
        btn.disabled = true;
        btn.classList.add('is-running');
        btn.title = t('game_running', '● Jogo em execução...');
      }
      const poll = setInterval(async () => {
        const st = await window.pywebview.api.get_game_status();
        if (!st || !st.running) {
          clearInterval(poll);
          if (btn) {
            btn.disabled = false;
            btn.classList.remove('is-running');
            btn.title = t('launch_game', '▶ Jogar NR2003');
          }
          // Importa automaticamente a corrida recém-gravada e abre o modal de evento
          if (st?.warning) {
            showAlert(getErrorText(st.warning));
          } else {
            await checkPendingTelemetryAndImport();
          }
        }
      }, 3000);
    }

    async function restoreAllTracks() {
      const res = await window.pywebview.api.restore_all_tracks();
      if (!res) return;
      if (res.error || res.error_code) {
        showAlert(getErrorText(res));
        return;
      }
      const restored = Number(res.restored) || 0;
      showAlert(tf(
        'restore_tracks_result',
        { count: restored },
        restored > 0
          ? `${restored} pista(s) restaurada(s).`
          : 'Nenhum backup de pista pendente.'
      ));
    }

    function updateNavButtons() {
      const pairs = [
        { selectId: 'seasonSelect', prevId: 'btnPrevSeason', nextId: 'btnNextSeason' },
        { selectId: 'importedRaceSelect', prevId: 'btnPrevRace', nextId: 'btnNextRace' },
      ];

      for (const { selectId, prevId, nextId } of pairs) {
        const sel = document.getElementById(selectId);
        const prevBtn = document.getElementById(prevId);
        const nextBtn = document.getElementById(nextId);
        if (!sel || !prevBtn || !nextBtn) continue;

        const validIndices = [...sel.options]
          .map((opt, idx) => (opt.value ? idx : -1))
          .filter(idx => idx !== -1);

        if (validIndices.length <= 1) {
          prevBtn.disabled = true;
          nextBtn.disabled = true;
          continue;
        }

        const currentIdx = sel.selectedIndex;
        const posInValid = validIndices.indexOf(currentIdx);

        if (posInValid === -1) {
          // Está em "-- Nenhuma --": permite ir para o primeiro ou último
          prevBtn.disabled = false;
          nextBtn.disabled = false;
        } else {
          prevBtn.disabled = posInValid <= 0;
          nextBtn.disabled = posInValid >= validIndices.length - 1;
        }
      }
    }

    async function stepSelect(selectId, delta, callback) {
      const sel = document.getElementById(selectId);
      if (!sel) return;

      const validIndices = [...sel.options]
        .map((opt, idx) => (opt.value ? idx : -1))
        .filter(idx => idx !== -1);

      if (!validIndices.length) return;

      const posInValid = validIndices.indexOf(sel.selectedIndex);
      let nextPos;

      if (posInValid === -1) {
        nextPos = delta > 0 ? 0 : validIndices.length - 1;
      } else {
        nextPos = posInValid + delta;
      }

      if (nextPos < 0 || nextPos >= validIndices.length) return;

      sel.selectedIndex = validIndices[nextPos];
      updateNavButtons();
      if (typeof callback === 'function') await callback();
    }

    let allTranslations = {};
    let currentLang = 'pt-BR';

    function dict() {
      return allTranslations[currentLang] || allTranslations['pt-BR'] || {};
    }

    // Formatação de datas conforme idioma:
    // pt-BR, es-ES, fr-FR, hi-IN, ar -> DD/MM/AA (sem ano: DD/MM)
    // en-US, zh-CN                   -> YY/MM/DD (sem ano: MM/DD)
    function usesYearMonthDay() {
      return currentLang === 'en-US' || currentLang === 'zh-CN';
    }

    function formatMonthDayByLang(month, day) {
      const m = String(month ?? '').trim();
      const d = String(day ?? '').trim();
      if (!m || !d) return '-';
      const mm = m.padStart(2, '0');
      const dd = d.padStart(2, '0');
      return usesYearMonthDay() ? `${mm}/${dd}` : `${dd}/${mm}`;
    }

    function formatDateByLang(dateStr) {
      const raw = String(dateStr ?? '').trim();
      if (!raw || raw === '-') return '-';

      let yy = '', mm = '', dd = '';
      // Formato ISO do banco: YYYY-MM-DD
      let match = raw.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
      if (match) {
        yy = match[1].slice(-2);
        mm = match[2].padStart(2, '0');
        dd = match[3].padStart(2, '0');
      } else {
        // Formato do HTML/telemetria do NR2003: MM/DD/YY ou MM/DD/YYYY
        match = raw.match(/^(\d{1,2})\/(\d{1,2})\/(\d{2,4})$/);
        if (match) {
          mm = match[1].padStart(2, '0');
          dd = match[2].padStart(2, '0');
          yy = match[3].slice(-2);
        } else {
          return raw;
        }
      }

      return usesYearMonthDay() ? `${yy}/${mm}/${dd}` : `${dd}/${mm}/${yy}`;
    }

    function updateNextRaceBanner() {
      const weatherSummary = document.getElementById('sumHistoricalWeather');
      const nextEvent = getNextPendingCalendarEvent();
      if (weatherSummary) {
        weatherSummary.textContent = nextEvent ? t(nextEvent.weather ? 'weather_yes' : 'weather_no') : '-';
      }
      const el = document.getElementById('nextRaceBanner');
      if (!el) return;

      const tracks = currentSeriesData?.tracks || [];
      if (!currentSeasonName || !tracks.length) {
        el.style.display = 'none';
        el.innerHTML = '';
        return;
      }

      const completedSet = new Set(
        (currentSeasonDetails?.races || [])
          .map(r => r.event_id)
          .filter(Boolean)
      );

      const nextEv = tracks.find(ev => !completedSet.has(ev.event));
      el.style.display = 'inline-flex';
      el.onclick = () => switchTab('tracks');

      if (!nextEv) {
        el.innerHTML = `<strong>${escapeHtml(t('season_completed', 'Temporada concluída'))}</strong>`;
        return;
      }

      const eventName = nextEv.name || '-';
      const dateLabel = formatMonthDayByLang(nextEv.month, nextEv.day);
      const prefix = t('next_race_label', 'Próxima Corrida');
      const trackLogoHtml = nextEv.track_dir
        ? `<img class="next-race-track-logo" data-track-logo="${escapeHtml(nextEv.track_dir)}" alt="">`
        : '';
      const weather = nextEv.weather;
      const weatherLabel = t('historical_weather_summary', 'Clima Histórico');
      const directions = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
      const weatherDetails = weather
        ? `${escapeHtml(String(weather.temperature))} °F · ${escapeHtml(weather.weather_conditions === 0 ? t('weather_clear') : t('weather_cloudy'))} · ${escapeHtml(directions[weather.wind_direction] || '-')} ${escapeHtml(String(weather.wind_speed))} mph`
        : escapeHtml(t('weather_no_data'));
      const weatherHtml = `<span class="next-race-weather"><span class="next-race-weather-label">${escapeHtml(weatherLabel)}</span><span class="next-race-weather-details">${weatherDetails}</span></span>`;

      el.innerHTML = `<span class="next-race-info">${escapeHtml(prefix)}: <strong>${escapeHtml(dateLabel)} - ${escapeHtml(eventName)}</strong>${trackLogoHtml}</span>${weatherHtml}`;
      hydrateTrackLogos(el);
      el.title = `${prefix}: ${eventName} - ${dateLabel}`;
    }

    function t(key, fallback = '') {
      const d = dict();
      return d[key] !== undefined ? d[key] : (fallback || key);
    }

    function tf(key, values, fallback = '') {
      return Object.entries(values).reduce(
        (text, [name, value]) => text.split(`{${name}}`).join(String(value)),
        t(key, fallback)
      );
    }

    function formatRaceCount(count) {
      const n = Number(count) || 0;
      const key = n === 1 ? 'cal_race_count' : 'cal_races_count';
      const fallback = n === 1 ? `${n} corrida` : `${n} corridas`;
      return tf(key, { count: n }, fallback);
    }

    function tSession(name) {
      const map = dict().sessions || {};
      return map[(name || '').trim().toLowerCase()] || name;
    }

    function tStat(label) {
      const map = dict().stats || {};
      return map[(label || '').trim().toUpperCase()] || label;
    }

    function tHeader(header) {
      const map = dict().headers || {};
      return map[(header || '').trim().toUpperCase()] || header;
    }

    function tStatus(status) {
      const map = dict().statuses || {};
      return map[(status || '').trim().toLowerCase()] || status;
    }

    function populateLanguageSelect() {
      const sel = document.getElementById('langSelect');
      if (!sel) return;
      sel.innerHTML = '';
      for (const [code, data] of Object.entries(allTranslations)) {
        const opt = document.createElement('option');
        opt.value = code;
        opt.textContent = data.name || code;
        sel.appendChild(opt);
      }
      sel.value = currentLang;
    }

    function applyLanguage(lang) {
      if (allTranslations[lang]) {
        currentLang = lang;
      } else {
        const first = Object.keys(allTranslations)[0];
        if (first) currentLang = first;
      }

      document.documentElement.lang = currentLang;
      document.querySelectorAll('[data-i18n]').forEach(el => {
        el.textContent = t(el.dataset.i18n, el.textContent);
      });
      document.querySelectorAll('[data-i18n-html]').forEach(el => {
        el.innerHTML = t(el.dataset.i18nHtml, el.innerHTML);
      });
      document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
        el.placeholder = t(el.dataset.i18nPlaceholder, el.placeholder);
      });
      document.querySelectorAll('[data-i18n-title]').forEach(el => {
        el.title = t(el.dataset.i18nTitle, el.title);
      });

      const sel = document.getElementById('langSelect');
      if (sel) sel.value = currentLang;

      // Atualiza também os textos gerados dinamicamente nas tabelas
      if (typeof rerenderLoadedViews === 'function') rerenderLoadedViews(true);
      if (typeof renderModalCalendarCards === 'function' && document.getElementById('seasonModal')?.classList.contains('open')) {
        renderModalCalendarCards();
      }
      updateNextRaceBanner();
      if (!currentSeasonName) clearSeasonDisplay();
    }

    async function changeLanguage(lang) {
      applyLanguage(lang);
      await window.pywebview.api.save_language(currentLang);
    }

    const PALETTES = [
      { id: 'graphite',  label: 'Graphite',  color: '#d9534a' },
      { id: 'stone',     label: 'Stone',     color: '#ecbe72' },
      { id: 'gold',      label: 'Gold',      color: '#d4a64a' },
      { id: 'forest',    label: 'Forest',    color: '#7cc16a' },
      { id: 'crimson',   label: 'Crimson',   color: '#e0563c' },
      { id: 'ocean',     label: 'Ocean',     color: '#3cb9c6' },
      { id: 'abyss',     label: 'Abyss',     color: '#9b7cf0' },
      { id: 'pailune',   label: 'Pailune',   color: '#8fb8e8' },
      { id: 'sunset',    label: 'Sunset',    color: '#f0954a' },
      { id: 'rose',      label: 'Rose',      color: '#e06c95' },
      { id: 'parchment', label: 'Parchment', color: '#c79a55' },
      { id: 'nr2003',    label: 'NR2003',    color: '#1c85c7' },
    ];

    let currentTheme = { mode: 'dark', palette: 'graphite' };

    function applyTheme(mode, palette) {
      currentTheme = {
        mode: mode === 'light' ? 'light' : 'dark',
        palette: palette || 'graphite',
      };

      if (currentTheme.mode === 'light') {
        document.body.setAttribute('data-mode', 'light');
      } else {
        document.body.removeAttribute('data-mode');
      }

      if (currentTheme.palette && currentTheme.palette !== 'graphite') {
        document.body.setAttribute('data-palette', currentTheme.palette);
      } else {
        document.body.removeAttribute('data-palette');
      }

      const btnDark = document.getElementById('btnModeDark');
      const btnLight = document.getElementById('btnModeLight');
      if (btnDark) btnDark.classList.toggle('active', currentTheme.mode === 'dark');
      if (btnLight) btnLight.classList.toggle('active', currentTheme.mode === 'light');

      document.querySelectorAll('.palette-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.palette === currentTheme.palette);
      });
    }

    function buildPaletteButtons() {
      const grid = document.getElementById('paletteGrid');
      if (!grid) return;
      grid.innerHTML = PALETTES.map(p => `
        <button class="palette-btn" data-palette="${p.id}" onclick="setThemePalette('${p.id}')">
          <span class="palette-swatch" style="background:${p.color};"></span>
          <span>${p.label}</span>
        </button>`).join('');
    }

    async function setThemeMode(mode) {
      applyTheme(mode, currentTheme.palette);
      await window.pywebview.api.save_theme(currentTheme.mode, currentTheme.palette);
    }

    async function setThemePalette(palette) {
      applyTheme(currentTheme.mode, palette);
      await window.pywebview.api.save_theme(currentTheme.mode, currentTheme.palette);
    }

    function openSettingsModal() {
      const pathEl = document.getElementById('settingsGamePath');
      if (pathEl) {
        pathEl.textContent = currentGameData ? currentGameData.game_dir : t('settings_no_folder');
      }
      populateGameExeSelect(); // <-- adicione esta linha
      document.getElementById('settingsDriverImages').checked = showDriverImages;
      applyTheme(currentTheme.mode, currentTheme.palette);
      document.getElementById('settingsModal').classList.add('open');
    }

    async function saveDriverImages(enabled) {
      const result = await window.pywebview.api.save_show_driver_images(enabled);
      showDriverImages = result.show_driver_images;
      rerenderLoadedViews(true);
    }

    function populateGameExeSelect() {
      const sel = document.getElementById('settingsGameExe');
      if (!sel) return;
      const exes = currentGameData?.executables || [];
      if (!exes.length) {
        sel.innerHTML = `<option value="">--</option>`;
        sel.disabled = true;
        return;
      }
      sel.disabled = false;
      sel.innerHTML = exes
        .map(name => `<option value="${name.replace(/"/g, '&quot;')}">${name}</option>`)
        .join('');
      const selected = currentGameData?.game_exe || exes[0];
      if (selected) sel.value = selected;
    }

    async function saveGameExe(exeName) {
      if (!exeName) return;
      const res = await window.pywebview.api.save_game_exe(exeName);
      if (res && (res.error || res.error_code)) {
        showAlert(getErrorText(res));
        return;
      }
      if (currentGameData) {
        currentGameData.game_exe = res.game_exe;
      }
    }

    function closeSettingsModal() {
      document.getElementById('settingsModal').classList.remove('open');
    }

    window.addEventListener('pywebviewready', async () => {
      buildPaletteButtons();
      const state = await window.pywebview.api.get_initial_state();
      showDriverImages = state.show_driver_images === true;

      allTranslations = state.translations || {};
      populateLanguageSelect();
      applyLanguage(state.language || 'pt-BR');
      if (state.unreadable_files?.length) {
        showAlert(tf('warn_unreadable_data', { files: state.unreadable_files.join(', ') }));
      }

      if (state.theme) {
        applyTheme(state.theme.mode, state.theme.palette);
      } else {
        applyTheme('dark', 'graphite');
      }
      if (state.game) {
        currentGameData = state.game;
        setText('settingsGamePath', state.game.game_dir);
      }
      if (state.recovered_tracks) {
        const notice = document.getElementById('recoveredTracksNotice');
        if (notice) {
          notice.textContent = t(
            'recovered_tracks_notice',
            'Os arquivos track.ini de pistas isoladas anteriormente foram restaurados automaticamente.'
          );
          notice.style.display = 'block';
          setTimeout(() => { notice.style.display = 'none'; }, 10000);
        }
      }
      await refreshSeasons(state.last_season || '', state.last_race || '');
    });

    function switchTab(name) {
      if (typeof hideTrackTooltipNow === 'function') hideTrackTooltipNow();
      document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
      document.querySelectorAll('.tab-panel').forEach(p => p.classList.toggle('active', p.id === `tab-${name}`));
    }

    function fillSelect(id, items, keepEmpty = true, emptyLabel = t('select')) {
      const sel = document.getElementById(id);
      sel.innerHTML = keepEmpty ? `<option value="">${emptyLabel}</option>` : '';
      for (const item of items) {
        const opt = document.createElement('option');
        if (typeof item === 'object' && item !== null) {
          opt.value = item.value;
          opt.textContent = item.label;
        } else {
          opt.value = item;
          opt.textContent = item;
        }
        sel.appendChild(opt);
      }
      updateNavButtons();
    }

    function resolveFullDriverName(carNum, rawName) {
      const car = currentPlayerInfo.car_info || {};
      const playerNum = (car.car_number || '').trim();
      const playerName = (currentPlayerInfo.player_full_name || '').trim();
      const num = (carNum || '').trim();
      const short = (rawName || '').trim().toLowerCase();

      // Se o número do carro for o que o player está usando, mostra o nome do player
      if (playerName && playerNum && num === playerNum) {
        return playerName;
      }

      if (num && short && driverNameMap.by_num_and_short[`${num}|${short}`]) {
        return driverNameMap.by_num_and_short[`${num}|${short}`];
      }
      if (short && driverNameMap.by_short[short]) {
        return driverNameMap.by_short[short];
      }
      if (num && driverNameMap.by_num[num]) {
        return driverNameMap.by_num[num];
      }
      return rawName || '-';
    }

    function getDriverManufacturer(driver) {
      if (!driver) return '';
      const manufacturer = String(driver.manufacturer || '').trim();
      if (manufacturer) return manufacturer;
      const make = String(driver.car_make ?? '').trim();
      return CAR_MAKE_MANUFACTURERS[make] || '';
    }

    function shortDriverKey(firstName, lastName) {
      const fn = String(firstName || '').trim().toLowerCase();
      const ln = String(lastName || '').trim().toLowerCase();
      if (fn && ln) return `${fn[0]} ${ln}`;
      return ln || fn;
    }

    function buildDriverManufacturerMap(drivers) {
      const map = { by_num_and_short: {}, by_short: {}, by_num: {} };
      for (const d of (drivers || [])) {
        const manufacturer = getDriverManufacturer(d);
        if (!manufacturer) continue;
        const num = String(d.car_number || '').trim();
        const short = shortDriverKey(d.first_name, d.last_name);
        if (num && short) map.by_num_and_short[`${num}|${short}`] = manufacturer;
        if (short && !map.by_short[short]) map.by_short[short] = manufacturer;
        if (num && !map.by_num[num]) map.by_num[num] = manufacturer;
      }
      return map;
    }

    function resolveManufacturer(carNum, rawName) {
      const car = currentPlayerInfo.car_info || {};
      const playerNum = String(car.car_number || '').trim();
      const playerMfr = getDriverManufacturer(car);
      const num = String(carNum || '').trim();
      const short = String(rawName || '').trim().toLowerCase();

      if (playerMfr && playerNum && num === playerNum) {
        return playerMfr;
      }
      if (num && short && driverManufacturerMap.by_num_and_short[`${num}|${short}`]) {
        return driverManufacturerMap.by_num_and_short[`${num}|${short}`];
      }
      if (short && driverManufacturerMap.by_short[short]) {
        return driverManufacturerMap.by_short[short];
      }
      if (num && driverManufacturerMap.by_num[num]) {
        return driverManufacturerMap.by_num[num];
      }
      return '';
    }

    function manufacturerCellHtml(manufacturer) {
      const name = String(manufacturer || '').trim();
      if (!name) return '-';
      const img = MANUFACTURER_IMAGES[name];
      if (!img) return escapeHtml(name);
      const alt = escapeHtml(name);
      return `<img src="${img}" alt="${alt}" class="manufacturer-img" onerror="this.replaceWith(document.createTextNode(this.alt))">`;
    }

    function driverImageHtml(file) {
      if (!showDriverImages) return '';
      const folder = String(currentSeasonDetails?.series_folder || '');
      const carFile = String(file || '');
      if (!folder || !/^[^\\/]+$/.test(folder) || !/^[^\\/]+\.car$/i.test(carFile) || folder === '.' || folder === '..') return '';
      const image = carFile.replace(/\.car$/i, '.png');
      return `<img class="driver-image" data-series="${escapeHtml(folder)}" data-image="${escapeHtml(image)}" alt="" onerror="this.remove()">`;
    }

    function driverSeriesImageHtml(file) {
      const folder = String(currentSeasonDetails?.series_folder || '');
      const carFile = String(file || '');
      if (!folder || !/^[^\\/]+$/.test(folder) || folder === '.' || folder === '..' || !/^[^\\/]+\.car$/i.test(carFile)) return '';
      const image = carFile.replace(/\.car$/i, '.png');
      return `<img class="driver-history-car-image" data-series="${escapeHtml(folder)}" data-image="${escapeHtml(image)}" alt="" onerror="this.remove()">`;
    }

    function driverImageForResult(carNum, rawName) {
      return driverImageHtml(driverFileForResult(carNum, rawName));
    }

    function driverFileForResult(carNum, rawName) {
      const drivers = currentSeriesData?.drivers || [];
      const num = String(carNum || '').trim();
      const name = String(rawName || '').trim().toLowerCase();
      const player = currentPlayerInfo.car_info || {};
      if (num && num === String(player.car_number || '').trim() && currentPlayerInfo.selected_car_file) {
        return currentPlayerInfo.selected_car_file;
      }
      const byName = d => shortDriverKey(d.first_name, d.last_name) === name || String(d.full_name || '').trim().toLowerCase() === name;
      const byNum = d => String(d.car_number || '').trim() === num;
      const driver = (num && name && drivers.find(d => byNum(d) && byName(d))) ||
        (name && drivers.find(byName)) || (num && drivers.find(byNum));
      return driver?.file || '';
    }

    const packedImageLoads = new WeakMap();

    async function loadPackedCarImages(root = document) {
      const images = Array.from(root.querySelectorAll('img[data-series][data-image]'));
      if (!images.length) {
        packedImageLoads.delete(root);
        root.style.visibility = '';
        return;
      }
      const targets = new Set(images.map(image => image.closest('table') || root));
      const load = {};
      for (const target of targets) {
        packedImageLoads.set(target, load);
        target.style.visibility = 'hidden';
      }
      await Promise.all(images.map(async image => {
        const series = image.dataset.series;
        const file = image.dataset.image;
        image.removeAttribute('data-series');
        image.removeAttribute('data-image');
        try {
          const dataUrl = await window.pywebview.api.get_car_image(series, file);
          if (!dataUrl || !image.isConnected) {
            image.remove();
            return;
          }
          await new Promise(resolve => {
            image.onload = resolve;
            image.onerror = () => { image.remove(); resolve(); };
            image.src = dataUrl;
          });
        } catch (_) {
          image.remove();
        }
      }));
      for (const target of targets) {
        if (packedImageLoads.get(target) === load) target.style.visibility = '';
      }
    }

    function rerenderLoadedViews(rerenderSeries = false) {
      if (currentSeasonDetails) renderChampionship(currentSeasonDetails);
      if (loadedRaceData) renderRaceSession(currentSessionIndex);
      if (rerenderSeries && currentSeriesData) {
        renderSeriesData(currentSeriesData, false);
      }
    }

    function showAlert(message, titleKey = 'alert_title') {
      const titleEl = document.getElementById('alertTitle');
      const msgEl = document.getElementById('alertMessage');
      const modal = document.getElementById('alertModal');
      if (!modal || !msgEl) return;

      if (titleEl) titleEl.textContent = t(titleKey, 'Aviso');
      msgEl.textContent = message;
      modal.classList.add('open');
    }

    function closeAlertModal() {
      const modal = document.getElementById('alertModal');
      if (modal) modal.classList.remove('open');
    }

    function getErrorText(res) {
      if (res && res.error_code) {
        return tf(
          res.error_code,
          res.error_args || {},
          res.error || res.error_code
        );
      }
      return (res && res.error) ? res.error : '';
    }

    function clearSeasonDisplay() {
      currentSeasonName = '';
      currentSeasonDetails = null;
      currentSeriesData = null;
      currentPlayerInfo = {};
      loadedRaceData = null;
      driverNameMap = { by_num_and_short: {}, by_short: {}, by_num: {} };
      driverManufacturerMap = { by_num_and_short: {}, by_short: {}, by_num: {} };

      document.getElementById('lblPlayer').textContent = '-';
      document.getElementById('lblSeries').textContent = '-';
      document.getElementById('lblSeries').title = '';
      document.getElementById('lblRoster').textContent = '-';
      document.getElementById('sumRaceCount').textContent = '0';
      const sumPointsEl = document.getElementById('sumPointsSystem');
      if (sumPointsEl) {
        const psLabel = t('points_system', 'Pontuação');
        sumPointsEl.title = psLabel;
        sumPointsEl.textContent = `${psLabel}: -`;
      }
      document.getElementById('sumPlayerCar').textContent = '-';
      document.getElementById('sumDrivers').textContent = '0';

      fillSelect('importedRaceSelect', [], true, t('none'));

      const ch = document.getElementById('championshipContainer');
      ch.className = 'empty';
      ch.innerHTML = t('empty_championship');

      document.getElementById('resultsContainer').className = 'empty';
      document.getElementById('resultsContainer').innerHTML = t('empty_results');

      document.getElementById('driversContainer').className = 'empty';
      document.getElementById('driversContainer').textContent = t('empty_drivers');

      document.getElementById('tracksContainer').className = 'empty';
      document.getElementById('tracksContainer').innerHTML = t('empty_tracks');
      tracksCalendarView = 'year';
      tracksCalendarMonth = null;
      if (typeof hideTrackTooltipNow === 'function') hideTrackTooltipNow();
      if (typeof closeCalendarCardModal === 'function') closeCalendarCardModal();
      updateNextRaceBanner();
      updateNavButtons();
    }

    let seasonBuilderMeta = null;
    let modalCalendarEvents = [];
    let modalInstalledTracks = [];
    let editingCalendarDbId = null;
    const trackLogoCache = new Map();
    let calendarDetailFilename = '';
    let tracksCalendarView = 'year';
    let tracksCalendarMonth = null;
    let tracksCalendarTooltipTimer = null;
    let tracksCalendarTooltipHideTimer = null;

    async function fetchTrackLogoCached(trackDir) {
      if (!trackDir) return '';
      if (trackLogoCache.has(trackDir)) return trackLogoCache.get(trackDir);
      try {
        const logo = await window.pywebview.api.get_track_logo(trackDir);
        if (logo) {
          trackLogoCache.set(trackDir, logo);
          return logo;
        }
      } catch (error) {
        console.error('Erro ao carregar logo da pista:', error);
      }
      return '';
    }

    function escapeHtml(text) {
      return String(text ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }

    function guessSeriesType(seriesFolder) {
      const low = String(seriesFolder || '').toLowerCase();
      if (low.includes('truck') || low.includes('cts') || low.includes('cwts')) return 'truck';
      if (low.includes('gns') || low.includes('bgn') || low.includes('nns') || low.includes('nxs') || low.includes('busch') || low.includes('xfinity') || low.includes('noaps')) return 'noaps';
      return 'cup';
    }

    function getOfficialSeriesNameFromMeta(seriesType, year) {
      const y = Number(year);
      if (!seasonBuilderMeta || !seasonBuilderMeta.series_names || !y) return '';
      const entries = seasonBuilderMeta.series_names[seriesType] || [];
      const found = entries.find(e => y >= Number(e.start_year) && y <= Number(e.end_year));
      return found ? found.name : '';
    }

    function updateSuggestedSeasonName() {
      const seriesType = document.getElementById('modalSeriesTypeSelect')?.value || 'cup';
      const year = document.getElementById('modalYearSelect')?.value || '';
      const nameInput = document.getElementById('newSeasonName');
      if (!nameInput) return;

      const official = getOfficialSeriesNameFromMeta(seriesType, year);
      if (official && year) {
        nameInput.value = `${official} ${year}`;
      } else if (year) {
        nameInput.value = `${year}`;
      }
    }

    function populateModalYearsForType(seriesType, preferredYear = '') {
      const sel = document.getElementById('modalYearSelect');
      if (!sel) return;
      const years = seasonBuilderMeta?.available_years?.[seriesType] || [];
      const prevVal = String(preferredYear || sel.value || '');
      sel.innerHTML = '';
      if (!years.length) {
        sel.innerHTML = '<option value="">--</option>';
        return;
      }
      for (const y of years) {
        const opt = document.createElement('option');
        opt.value = String(y);
        opt.textContent = String(y);
        sel.appendChild(opt);
      }
      if (prevVal && years.map(String).includes(prevVal)) {
        sel.value = prevVal;
      } else if (years.includes(2003)) {
        sel.value = '2003';
      } else {
        sel.value = String(years[0]);
      }
    }

    function getPointsSystemForYear(year) {
      const y = Number(year);
      const list = seasonBuilderMeta?.points_systems || [];
      if (!list.length) return '1949-2003';
      for (const label of list) {
        const parts = String(label).replace(/[–—]/g, '-').split('-');
        if (parts.length === 2) {
          const startY = Number(parts[0]);
          const endY = Number(parts[1]);
          if (y >= startY && y <= endY) return label;
        }
      }
      return list[0];
    }

    function renderPointsSystemTooltip(yearRange = '', targetId = 'pointsSystemTooltip') {
      const tip = document.getElementById(targetId);
      if (!tip) return;
      const sel = document.getElementById('modalPointsSystemSelect');
      const key = yearRange || sel?.value || '';
      const entry = seasonBuilderMeta?.points_systems_data?.[key];
      if (!entry || !entry.points_by_position) {
        tip.innerHTML = '';
        return;
      }

      const entries = Object.entries(entry.points_by_position).sort((a, b) => {
        const na = parseInt(a[0], 10) || 999;
        const nb = parseInt(b[0], 10) || 999;
        return na - nb;
      });
      const mid = Math.ceil(entries.length / 2);
      const col1 = entries.slice(0, mid);
      const col2 = entries.slice(mid);

      const renderCol = (items) =>
        items.map(([pos, pts]) =>
          `<div class="points-tooltip-row"><span>${escapeHtml(pos)}</span><strong>${escapeHtml(pts)}</strong></div>`
        ).join('');

      const bonus = entry.bonus_points || {};
      const bonusLines = [];
      if (Number(bonus.win_the_race) > 0) bonusLines.push(`<div>Win: <strong>+${bonus.win_the_race}</strong></div>`);
      if (Number(bonus.lead_a_lap) > 0) bonusLines.push(`<div>Lead a lap: <strong>+${bonus.lead_a_lap}</strong></div>`);
      if (Number(bonus.lead_the_most_laps) > 0) bonusLines.push(`<div>Most laps led: <strong>+${bonus.lead_the_most_laps}</strong></div>`);

      tip.innerHTML = `
        <div class="points-tooltip-title">${escapeHtml(t('points_system', 'Pontuação'))}: ${escapeHtml(key)}</div>
        <div class="points-tooltip-cols">
          <div class="points-tooltip-col">${renderCol(col1)}</div>
          <div class="points-tooltip-col">${renderCol(col2)}</div>
        </div>
        ${bonusLines.length ? `<div class="points-tooltip-bonus">${bonusLines.join('')}</div>` : ''}
      `;
    }

    function populateModalPointsSystems(selectedValue = '') {
      const sel = document.getElementById('modalPointsSystemSelect');
      if (!sel) return;
      const list = seasonBuilderMeta?.points_systems || ['1949-2003'];
      sel.innerHTML = list.map(label => `<option value="${escapeHtml(label)}">${escapeHtml(label)}</option>`).join('');
      if (selectedValue && list.includes(selectedValue)) {
        sel.value = selectedValue;
      } else if (list.length) {
        sel.value = list[0];
      }
      renderPointsSystemTooltip(sel.value);
    }

    async function openSeasonModal() {
      if (!currentGameData) {
        showAlert(t('missing_game_folder_before_season'));
        return;
      }

      document.getElementById('newSeasonName').value = '';
      document.getElementById('builderHistoricalWeather').checked = false;
      fillSelect('modalPlayerSelect', currentGameData.players, false);
      fillSelect('modalSeriesSelect', currentGameData.series.map(series => ({
        value: series.value, label: `${series.label} (${series.value})`,
      })), false);

      seasonBuilderMeta = await window.pywebview.api.get_season_builder_meta();
      const firstSeries = document.getElementById('modalSeriesSelect').value;
      const guessedType = guessSeriesType(firstSeries);
      document.getElementById('modalSeriesTypeSelect').value = guessedType;
      populateModalYearsForType(guessedType);
      const initialYear = document.getElementById('modalYearSelect').value;
      populateModalPointsSystems(getPointsSystemForYear(initialYear));

      document.getElementById('seasonModal').classList.add('open');

      await onModalSeriesOrPlayerChange();
      await onModalTypeOrYearChange();
    }

    async function onModalSeriesTypeChange() {
      const seriesType = document.getElementById('modalSeriesTypeSelect').value;
      populateModalYearsForType(seriesType);
      await onModalTypeOrYearChange();
    }

    async function onModalTypeOrYearChange() {
      const seriesType = document.getElementById('modalSeriesTypeSelect').value;
      const year = Number(document.getElementById('modalYearSelect').value || 0);
      updateSuggestedSeasonName();
      if (year) {
        populateModalPointsSystems(getPointsSystemForYear(year));
      }

      if (!seriesType || !year) {
        modalCalendarEvents = [];
        modalInstalledTracks = [];
        renderModalCalendarCards();
        return;
      }

      const preview = await window.pywebview.api.get_calendar_preview(seriesType, year);
      if (preview && (preview.error || preview.error_code)) {
        showAlert(getErrorText(preview));
        return;
      }

      if (preview?.suggested_name) {
        document.getElementById('newSeasonName').value = preview.suggested_name;
      }

      modalCalendarEvents = (preview?.events || []).map(ev => ({
        ...ev,
        discarded: false,
      }));
      modalInstalledTracks = preview?.installed_tracks || [];
      renderModalCalendarCards();
    }

    function renderModalCalendarCards() {
      const grid = document.getElementById('modalCalendarGrid');
      const stats = document.getElementById('modalCalendarStats');
      if (!grid) return;

      const total = modalCalendarEvents.length;
      const discarded = modalCalendarEvents.filter(e => e.discarded).length;
      const active = modalCalendarEvents.filter(e => !e.discarded);
      const unmatched = active.filter(e => !e.matched || !e.track_dir).length;
      const matched = active.length - unmatched;

      if (stats) {
        stats.innerHTML = `
          <span class="cal-badge">${t('cal_total', 'Total')}: ${total}</span>
          <span class="cal-badge ok">✓ ${t('cal_matched', 'Vinculadas')}: ${matched}</span>
          ${unmatched > 0 ? `<span class="cal-badge err">! ${t('cal_unmatched', 'Pendentes')}: ${unmatched}</span>` : ''}
          ${discarded > 0 ? `<span class="cal-badge discard">${t('cal_discarded', 'Descartadas')}: ${discarded}</span>` : ''}
        `;
      }

      if (!total) {
        grid.innerHTML = `<div class="empty" style="grid-column:1/-1;">${t('cal_empty_year', 'Nenhuma corrida encontrada no banco para este ano e tipo de série.')}</div>`;
        return;
      }

      grid.innerHTML = modalCalendarEvents.map((ev, idx) => {
        const isUnmatched = !ev.discarded && (!ev.matched || !ev.track_dir);
        const cls = ev.discarded ? 'cal-card discarded' : (isUnmatched ? 'cal-card unmatched' : 'cal-card');
        const folderLabel = ev.track_dir
          ? `📁 ${escapeHtml(ev.track_dir)}`
          : `⚠ ${t('cal_track_not_found', 'Pasta não encontrada — clique para vincular')}`;
        const statusBadge = ev.discarded
          ? `<span class="cal-badge discard">${t('cal_discarded_badge', 'Descartado')}</span>`
          : (isUnmatched ? `<span class="cal-badge err">${t('cal_unmatched_badge', 'Não vinculada')}</span>` : '');

        const weatherBadges = document.getElementById('builderHistoricalWeather').checked
          ? buildWeatherBadges(ev.weather) : '';
        return `
          <div class="${cls}" onclick="openResolveTrackModal(${ev.id})">
            <div class="cal-card-top">
              <div class="cal-card-track">${escapeHtml(ev.track)}</div>
              <span class="cal-card-index">#${idx + 1}</span>
            </div>
            <div class="cal-card-folder">${folderLabel}</div>
            <div class="cal-card-event">${escapeHtml(ev.race)}</div>
            <div class="cal-card-badges">
              <span class="cal-badge">${escapeHtml(formatDateByLang(ev.date))}</span>
              <span class="cal-badge">${ev.laps} ${t('cal_laps_badge', 'voltas')}</span>
              ${statusBadge}
            </div>
            ${weatherBadges}
          </div>`;
      }).join('');
    }

    function openResolveTrackModal(dbId) {
      const ev = modalCalendarEvents.find(e => e.id === dbId);
      if (!ev) return;

      editingCalendarDbId = dbId;
      const infoEl = document.getElementById('resolveTrackDbInfo');
      if (infoEl) {
        infoEl.textContent = `${ev.track} — ${ev.race} (${formatDateByLang(ev.date)}, ${ev.laps} ${t('cal_laps_badge', 'voltas')})`;
      }

      const trackSel = document.getElementById('resolveTrackDirSelect');
      trackSel.innerHTML = `<option value="">${t('select', '-- Selecione --')}</option>`;
      for (const tr of modalInstalledTracks) {
        const opt = document.createElement('option');
        opt.value = tr.track_dir;
        opt.textContent = `${tr.track_name} (${tr.track_dir})`;
        trackSel.appendChild(opt);
      }
      if (ev.track_dir) {
        trackSel.value = ev.track_dir;
      }

      const eventSel = document.getElementById('resolveEventSelect');
      eventSel.innerHTML = '';
      const usedEventKeys = new Set(
        modalCalendarEvents
          .filter(item => !item.discarded && item.id !== ev.id)
          .map(item => `${Number(item.month || 0)}-${Number(item.day || 0)}|${item.race.trim().toLowerCase()}`)
      );

      for (const item of modalCalendarEvents) {
        const opt = document.createElement('option');
        opt.value = String(item.id);
        const itemKey = `${Number(item.month || 0)}-${Number(item.day || 0)}|${item.race.trim().toLowerCase()}`;
        const isDuplicate = item.id !== ev.id && usedEventKeys.has(itemKey);
        opt.textContent = `${formatMonthDayByLang(item.month, item.day)} — ${item.race} (${item.track})${isDuplicate ? ' [já usado]' : ''}`;
        if (isDuplicate) opt.disabled = true;
        eventSel.appendChild(opt);
      }
      eventSel.value = String(ev.id);

      const discardBtn = document.getElementById('btnToggleDiscardEvent');
      if (discardBtn) {
        discardBtn.textContent = ev.discarded
          ? t('restore_event', 'Restaurar Evento')
          : t('discard_event', 'Descartar Evento');
      }

      document.getElementById('resolveTrackModal').classList.add('open');
    }

    function closeResolveTrackModal() {
      editingCalendarDbId = null;
      document.getElementById('resolveTrackModal').classList.remove('open');
    }

    function toggleDiscardModalEvent() {
      if (editingCalendarDbId === null) return;
      const ev = modalCalendarEvents.find(e => e.id === editingCalendarDbId);
      if (!ev) return;
      ev.discarded = !ev.discarded;
      closeResolveTrackModal();
      renderModalCalendarCards();
    }

    async function confirmResolveTrack() {
      if (editingCalendarDbId === null) return;
      const ev = modalCalendarEvents.find(e => e.id === editingCalendarDbId);
      if (!ev) return;

      const selectedDir = document.getElementById('resolveTrackDirSelect').value;
      const selectedEventId = Number(document.getElementById('resolveEventSelect').value || ev.id);

      if (!selectedDir) {
        if (ev.track_dir) {
          const res = await window.pywebview.api.delete_track_alias(ev.track);
          if (res && (res.error || res.error_code)) {
            showAlert(getErrorText(res));
            return;
          }
          const targetDbLow = ev.track.trim().toLowerCase();
          for (const item of modalCalendarEvents) {
            if (item.track.trim().toLowerCase() === targetDbLow) {
              item.track_dir = '';
              item.track_name = '';
              item.track_length = '';
              item.max_starters = '';
              item.speed_limit_mph = '';
              item.matched = false;
              item.match_source = '';
            }
          }
          closeResolveTrackModal();
          renderModalCalendarCards();
          return;
        }
        showAlert(t('resolve_track_required', 'Selecione uma pasta de pista em \\tracks ou descarte o evento.'));
        return;
      }

      // Valida se a combinação [Dia/Mês - Nome do Evento] já foi usada em outra corrida ativa
      const chosenEv = modalCalendarEvents.find(e => e.id === selectedEventId);
      const targetEv = (chosenEv && chosenEv.id !== ev.id) ? chosenEv : ev;
      const targetRaceName = targetEv.race.trim();
      const targetRaceLow = targetRaceName.toLowerCase();
      const targetDateKey = `${Number(targetEv.month || 0)}-${Number(targetEv.day || 0)}`;

      const duplicateEvent = modalCalendarEvents.find(item =>
        !item.discarded &&
        item.id !== ev.id &&
        `${Number(item.month || 0)}-${Number(item.day || 0)}` === targetDateKey &&
        item.race.trim().toLowerCase() === targetRaceLow
      );
      if (duplicateEvent) {
        showAlert(`O evento "${formatMonthDayByLang(targetEv.month, targetEv.day)} — ${targetRaceName}" já foi usado e não pode ser selecionado uma segunda vez.`);
        return;
      }

      const res = await window.pywebview.api.save_track_alias(ev.track, selectedDir);
      if (res && (res.error || res.error_code)) {
        showAlert(getErrorText(res));
        return;
      }

      // Atualiza o nome do evento se o usuário escolheu outro evento da lista
      if (chosenEv && chosenEv.id !== ev.id) {
        ev.race = chosenEv.race;
        ev.laps = chosenEv.laps;
      }

      // Aplica automaticamente o alias a todos os cards do mesmo db_track na prévia atual
      const targetDbLow = ev.track.trim().toLowerCase();
      for (const item of modalCalendarEvents) {
        if (item.track.trim().toLowerCase() === targetDbLow) {
          item.track_dir = res.track_dir;
          item.track_name = res.track_name;
          item.track_length = res.track_length || '';
          item.max_starters = res.max_starters || '';
          item.speed_limit_mph = res.speed_limit_mph || '';
          item.matched = true;
          item.match_source = 'alias';
        }
      }
      ev.discarded = false;

      closeResolveTrackModal();
      renderModalCalendarCards();
    }

    async function onModalSeriesOrPlayerChange() {
      const player = document.getElementById('modalPlayerSelect').value;
      const series = document.getElementById('modalSeriesSelect').value;
      if (!series) {
        fillSelect('modalRosterSelect', [], true, t('select_series_first'));
        return;
      }
      const res = await window.pywebview.api.get_series_rosters(series, player);
      fillSelect('modalRosterSelect', res.rosters || [], false);
      if (res.selected_roster) {
        document.getElementById('modalRosterSelect').value = res.selected_roster;
      }
    }

    function closeSeasonModal() {
      document.getElementById('seasonModal').classList.remove('open');
    }

    async function refreshSeasons(selectName = '', selectRace = '') {
      const state = await window.pywebview.api.get_seasons_state();
      fillSelect('seasonSelect', state.seasons, true, t('none'));

      const target = (selectName && state.seasons.includes(selectName))
        ? selectName
        : (state.seasons.length ? state.seasons[0] : '');
      if (target) {
        document.getElementById('seasonSelect').value = target;
        currentSeasonName = target;
        await loadSeasonDetails(target);

        const raceSel = document.getElementById('importedRaceSelect');
        if (selectRace && raceSel && [...raceSel.options].some(o => o.value === selectRace)) {
          raceSel.value = selectRace;
          await onImportedRaceSelect();
        }
      } else {
        clearSeasonDisplay();
      }
    }

    async function confirmCreateSeason() {
      const name = document.getElementById('newSeasonName').value.trim();
      const player = document.getElementById('modalPlayerSelect').value;
      const series = document.getElementById('modalSeriesSelect').value;
      const roster = document.getElementById('modalRosterSelect').value;
      const year = Number(document.getElementById('modalYearSelect').value || 0);
      const seriesType = document.getElementById('modalSeriesTypeSelect').value || 'cup';
      const pointsSystem = document.getElementById('modalPointsSystemSelect').value || '1949-2003';

      const activeCalendar = modalCalendarEvents.filter(e => !e.discarded);
      const unmatchedCount = activeCalendar.filter(e => !e.track_dir).length;
      if (unmatchedCount > 0) {
        showAlert(tf('cal_unmatched_before_create', { count: unmatchedCount }, `Existem ${unmatchedCount} pista(s) não vinculadas (borda vermelha). Vincule ou descarte antes de criar a temporada.`));
        return;
      }

      // Impede o mesmo evento duplicado na mesma pista e mesmo dia
      const seenTrackEvents = new Set();
      for (const item of activeCalendar) {
        const key = `${item.track_dir.trim().toLowerCase()}|${item.race.trim().toLowerCase()}|${Number(item.month || 0)}-${Number(item.day || 0)}`;
        if (seenTrackEvents.has(key)) {
          showAlert(`Evento duplicado encontrado na mesma pista e dia: "${item.race}" (${item.track} — ${formatMonthDayByLang(item.month, item.day)}). Altere ou descarte um dos eventos antes de criar a temporada.`);
          return;
        }
        seenTrackEvents.add(key);
      }

      const res = await window.pywebview.api.create_season(
        name,
        player,
        series,
        roster,
        year,
        seriesType,
        activeCalendar,
        pointsSystem
      );
      if (res.error || res.error_code) {
        showAlert(getErrorText(res));
        return;
      }
      closeSeasonModal();
      await refreshSeasons(res.name);
      switchTab('championship');
    }

    function confirmDelete(message) {
      const modal = document.getElementById('confirmDeleteModal');
      const messageEl = document.getElementById('confirmDeleteMessage');
      const cancel = document.getElementById('confirmDeleteCancel');
      const accept = document.getElementById('confirmDeleteAccept');
      if (!modal || !messageEl || !cancel || !accept || modal.classList.contains('open')) {
        return Promise.resolve(false);
      }
      const previousFocus = document.activeElement;
      messageEl.textContent = message;
      modal.classList.add('open');
      cancel.focus();
      return new Promise(resolve => {
        function finish(confirmed) {
          modal.classList.remove('open');
          cancel.removeEventListener('click', onCancel);
          accept.removeEventListener('click', onAccept);
          document.removeEventListener('keydown', onKeydown);
          previousFocus?.focus();
          resolve(confirmed);
        }
        function onCancel() { finish(false); }
        function onAccept() { finish(true); }
        function onKeydown(event) {
          if (event.key === 'Escape') {
            event.preventDefault();
            finish(false);
          }
        }
        cancel.addEventListener('click', onCancel);
        accept.addEventListener('click', onAccept);
        document.addEventListener('keydown', onKeydown);
      });
    }

    async function deleteCurrentSeason() {
      await deleteSeasonByName(currentSeasonName);
    }

    async function deleteSeasonByName(seasonName) {
      if (!seasonName) return;
      if (!await confirmDelete(tf('delete_season_confirm', { season: seasonName }))) return;
      const wasCurrent = seasonName === currentSeasonName;
      const selectedRace = document.getElementById('importedRaceSelect')?.value || '';
      await window.pywebview.api.delete_season(seasonName);
      if (clearDataSeasonRacesName === seasonName) {
        closeSeasonRacesModal();
      }
      if (wasCurrent) {
        await refreshSeasons();
        await window.pywebview.api.save_last_selection(currentSeasonName || '', '');
      } else if (currentSeasonName) {
        await refreshSeasons(currentSeasonName, selectedRace);
      } else {
        const state = await window.pywebview.api.get_seasons_state();
        fillSelect('seasonSelect', state.seasons, true, t('none'));
        document.getElementById('seasonSelect').value = '';
        updateNavButtons();
      }
      await loadClearDataSeasons();
    }

    function openClearDataModal() {
      const modal = document.getElementById('clearDataModal');
      if (!modal) return;
      modal.classList.add('open');
      loadClearDataSeasons();
    }

    function closeClearDataModal() {
      document.getElementById('clearDataModal')?.classList.remove('open');
      closeSeasonRacesModal();
    }

    function closeSeasonRacesModal() {
      document.getElementById('clearSeasonRacesModal')?.classList.remove('open');
      clearDataSeasonRacesName = '';
    }

    async function loadClearDataSeasons() {
      const state = await window.pywebview.api.get_seasons_state();
      const names = state?.seasons || [];
      const details = await Promise.all(
        names.map(name => window.pywebview.api.get_season_details(name))
      );
      clearDataSeasons = details
        .filter(d => d && !d.error && !d.error_code)
        .map(d => ({ name: d.name, races: d.races || [] }));
      renderClearDataSeasonList();
      if (document.getElementById('clearSeasonRacesModal')?.classList.contains('open')) {
        renderClearSeasonRacesList();
      }
    }

    function renderClearDataSeasonList() {
      const cont = document.getElementById('clearDataSeasonList');
      if (!cont) return;
      if (!clearDataSeasons.length) {
        cont.innerHTML = `<div class="empty clear-data-empty">${escapeHtml(t('clear_data_empty', 'Nenhuma temporada salva.'))}</div>`;
        return;
      }
      cont.innerHTML = clearDataSeasons.map(season => {
        const racesCount = (season.races || []).length;
        const countLabel = formatRaceCount(racesCount);
        const seasonName = escapeHtml(season.name);
        return `
          <div class="clear-data-row">
            <button type="button" class="clear-data-season-btn" data-season="${seasonName}"
              onclick="openSeasonRacesModal(this.dataset.season)">
              <span class="clear-data-season-name">${seasonName}</span>
              <span class="clear-data-season-meta">${escapeHtml(countLabel)}</span>
            </button>
            <button type="button" class="danger clear-data-delete-btn" data-season="${seasonName}"
              onclick="deleteSeasonFromClearData(this.dataset.season)"
              data-i18n-title="delete_season_title" title="${escapeHtml(t('delete_season_title', 'Excluir'))}">✕</button>
          </div>`;
      }).join('');
    }

    function openSeasonRacesModal(seasonName) {
      const season = clearDataSeasons.find(s => s.name === seasonName);
      if (!season) return;
      clearDataSeasonRacesName = seasonName;
      const titleEl = document.getElementById('clearSeasonRacesTitle');
      if (titleEl) titleEl.textContent = seasonName;
      renderClearSeasonRacesList();
      document.getElementById('clearSeasonRacesModal').classList.add('open');
    }

    function renderClearSeasonRacesList() {
      const cont = document.getElementById('clearSeasonRacesList');
      if (!cont) return;
      const season = clearDataSeasons.find(s => s.name === clearDataSeasonRacesName);
      if (!season) {
        closeSeasonRacesModal();
        return;
      }
      const races = season.races || [];
      if (!races.length) {
        cont.innerHTML = `<div class="empty clear-data-empty">${escapeHtml(t('clear_data_no_races', 'Nenhuma corrida salva nesta temporada.'))}</div>`;
        return;
      }
      const seasonName = escapeHtml(season.name);
      cont.innerHTML = races.map(race => {
        const title = race.track && race.track !== '-' ? race.track : race.filename;
        const metaParts = [];
        if (race.filename && race.filename !== title) metaParts.push(race.filename);
        const dateText = formatDateByLang(race.display_date || race.date || '');
        if (dateText && dateText !== '-') metaParts.push(dateText);
        const meta = metaParts.join(' · ');
        return `
          <div class="clear-data-row">
            <div class="clear-data-race-info">
              <div class="clear-data-race-title">${escapeHtml(title)}</div>
              ${meta ? `<div class="clear-data-race-meta">${escapeHtml(meta)}</div>` : ''}
            </div>
            <button type="button" class="danger clear-data-delete-btn" data-season="${seasonName}"
              data-filename="${escapeHtml(race.filename)}"
              onclick="deleteRaceFromClearData(this.dataset.season, this.dataset.filename)">${escapeHtml(t('delete_action', 'Excluir'))}</button>
          </div>`;
      }).join('');
    }

    async function deleteSeasonFromClearData(seasonName) {
      await deleteSeasonByName(seasonName);
    }

    async function deleteRaceFromClearData(seasonName, filename) {
      if (!seasonName || !filename) return;
      if (!await confirmDelete(tf('remove_race_confirm', { filename, season: seasonName }))) return;
      const wasCurrent = seasonName === currentSeasonName;
      const selectedRace = document.getElementById('importedRaceSelect')?.value || '';
      const res = await window.pywebview.api.remove_race_from_season(seasonName, filename);
      if (res && (res.error || res.error_code)) {
        showAlert(getErrorText(res));
        return;
      }
      if (wasCurrent) {
        if (loadedRaceData && loadedRaceData.filename === filename) {
          loadedRaceData = null;
          const resultsContainer = document.getElementById('resultsContainer');
          resultsContainer.className = 'empty';
          resultsContainer.innerHTML = t('empty_results_select');
        }
        const nextSelectedRace = selectedRace === filename ? '' : selectedRace;
        await refreshSeasons(currentSeasonName, nextSelectedRace);
        await window.pywebview.api.save_last_selection(currentSeasonName || '', nextSelectedRace);
      }
      await loadClearDataSeasons();
    }

    async function onSeasonChange() {
      const name = document.getElementById('seasonSelect').value;
      loadedRaceData = null;
      currentSessionIndex = 0;
      tracksCalendarView = 'year';
      tracksCalendarMonth = null;
      if (typeof hideTrackTooltipNow === 'function') hideTrackTooltipNow();
      if (typeof closeCalendarCardModal === 'function') closeCalendarCardModal();
      if (!name) {
        clearSeasonDisplay();
        await window.pywebview.api.save_last_selection('', '');
        return;
      }
      currentSeasonName = name;
      document.getElementById('importedRaceSelect').value = '';
      const resultsContainer = document.getElementById('resultsContainer');
      resultsContainer.className = 'empty';
      resultsContainer.innerHTML = t('empty_results_select');
      await loadSeasonDetails(name);
      updateNavButtons();
    }

    async function renderSummaryPointsTooltip() {
      const psKey = currentSeasonDetails?.points_system || '1949-2003';
      if (!seasonBuilderMeta?.points_systems_data && window.pywebview?.api?.get_season_builder_meta) {
        try {
          seasonBuilderMeta = await window.pywebview.api.get_season_builder_meta();
        } catch (e) {}
      }
      renderPointsSystemTooltip(psKey, 'sumPointsSystemTooltip');
    }

    async function loadSeasonDetails(name) {
      const details = await window.pywebview.api.get_season_details(name);
      if (details.error || details.error_code) {
        showAlert(getErrorText(details));
        return;
      }
      currentSeasonDetails = details;

      document.getElementById('lblPlayer').textContent = details.player_name || '-';
      document.getElementById('lblSeries').textContent = details.series_name || '-';
      document.getElementById('lblSeries').title = details.series_folder || '';
      document.getElementById('lblRoster').textContent = details.roster_file || '-';

      document.getElementById('sumRaceCount').textContent = details.races.length;
      const sumPointsEl = document.getElementById('sumPointsSystem');
      if (sumPointsEl) {
        const psLabel = t('points_system', 'Pontuação');
        sumPointsEl.title = psLabel;
        sumPointsEl.textContent = `${psLabel}: ${details.points_system || '1949-2003'}`;
      }

      const previousRace = document.getElementById('importedRaceSelect').value;
      const raceOpts = details.races.map(r => ({
        value: r.filename,
        label: `${r.track !== '-' ? r.track : r.filename}`
      }));
      fillSelect('importedRaceSelect', raceOpts, !raceOpts.length, t('none'));
      if (raceOpts.some(r => r.value === previousRace)) {
        document.getElementById('importedRaceSelect').value = previousRace;
      }

      // Carrega os dados da série/roster/player fixos desta temporada
      driverNameMap = { by_num_and_short: {}, by_short: {}, by_num: {} };
      driverManufacturerMap = { by_num_and_short: {}, by_short: {}, by_num: {} };
      currentPlayerInfo = {};
      document.getElementById('sumPlayerCar').textContent = '-';
      document.getElementById('sumDrivers').textContent = '0';

      if (currentGameData && details.series_folder) {
        if (details.player_folder) {
          currentPlayerInfo = await window.pywebview.api.get_player_series_info(
            details.player_folder,
            details.series_folder
          );
          const car = currentPlayerInfo.car_info || {};
          const num = car.car_number ? `#${car.car_number.trim()} ` : '';
          const playerName = currentPlayerInfo.player_full_name || car.full_name || currentPlayerInfo.selected_car_file || '-';
          document.getElementById('sumPlayerCar').textContent = `${num}${playerName}`;
        }

        const seriesData = await window.pywebview.api.load_series_data(
          details.series_folder,
          details.roster_file || '',
          details.name || ''
        );
        if (seriesData.error || seriesData.error_code) {
          showAlert(getErrorText(seriesData));
          return;
        }
        renderSeriesData(seriesData);
      }

      renderChampionship(details);
      await onImportedRaceSelect();
    }

    async function importHtml() {
      if (!currentSeasonName) {
        showAlert(t('season_required_before_import'));
        openSeasonModal();
        return;
      }
      const res = await window.pywebview.api.import_race_html(currentSeasonName);
      if (!res) return;
      if (res.error || res.error_code) {
        showAlert(getErrorText(res));
        return;
      }

      if (res.warning) {
        showAlert(getErrorText(res.warning));
      } else if (res.skipped && res.skipped.length) {
        showAlert(tf('imported_duplicates', { files: res.skipped.join(', ') }));
      }

      await refreshSeasons(currentSeasonName);
      if (res.imported && res.imported.length) {
        document.getElementById('importedRaceSelect').value = res.imported[0];
        await onImportedRaceSelect();
      }
      switchTab('championship');
      queueEventAssignment(res.imported_items);
    }

    async function openSelectedRaceFromChamp() {
      const sel = document.getElementById('champRaceSelect');
      if (!sel || !sel.value) return;
      document.getElementById('importedRaceSelect').value = sel.value;
      await onImportedRaceSelect();
      switchTab('results');
    }

    async function onChampRaceSelect() {
      const champSel = document.getElementById('champRaceSelect');
      const topSel = document.getElementById('importedRaceSelect');
      if (!champSel || !topSel) return;
      topSel.value = champSel.value;
      await onImportedRaceSelect();
    }

    function isPlayerNameOrNum(carNum, driverName) {
      const car = currentPlayerInfo.car_info || {};
      const playerNum = (car.car_number || '').trim();
      const full = (car.full_name || '').trim().toLowerCase();
      const first = (car.first_name || '').trim().toLowerCase();
      const last = (car.last_name || '').trim().toLowerCase();

      if (playerNum && carNum && carNum.trim() === playerNum) return true;
      if (driverName) {
        const d = driverName.trim().toLowerCase();
        if (full && d === full) return true;
        if (last) {
          const shortName = first ? `${first[0]} ${last}` : last;
          if (d === shortName || d.endsWith(last)) return true;
        }
      }
      return false;
    }

    function renderChampionship(details) {
      const cont = document.getElementById('championshipContainer');

      const st = details.season_times || {};
      const timeCardsHtml = (st.total > 0 || st.practice > 0 || st.qualifying > 0 || st.race > 0)
        ? `
          <div class="season-time-cards">
            <div class="season-time-card">
              <div class="label">${tSession('Practice')} (${t('total', 'Total')})</div>
              <div class="value">${formatDurationHM(st.practice || 0)}</div>
            </div>
            <div class="season-time-card">
              <div class="label">${tSession('Qualifying')} (${t('total', 'Total')})</div>
              <div class="value">${formatDurationHM(st.qualifying || 0)}</div>
            </div>
            <div class="season-time-card">
              <div class="label">${tSession('Race')} (${t('total', 'Total')})</div>
              <div class="value">${formatDurationHM(st.race || 0)}</div>
            </div>
            <div class="season-time-card">
              <div class="label">${t('total_time', 'Tempo Total')}</div>
              <div class="value">${formatDurationHM(st.total || 0)}</div>
            </div>
          </div>`
        : '';

      const selectedRace = document.getElementById('importedRaceSelect')?.value || '';
      const champOptions = [];
      const seasonRaces = details.races || [];
      const usedRaceFilenames = new Set();

      for (const ev of (details.calendar || [])) {
        const linkedRace = seasonRaces.find(
          r => r.event_id && r.event_id === ev.event && !usedRaceFilenames.has(r.filename)
        ) || null;
        const eventName = ev.name || ev.db_track || ev.track_name || ev.track_dir || ev.event;
        if (linkedRace) {
          usedRaceFilenames.add(linkedRace.filename);
          champOptions.push({
            value: linkedRace.filename,
            label: `${eventName} (${formatDateByLang(linkedRace.date)})`,
          });
        } else {
          const eventDate = (ev.month && ev.day)
            ? formatMonthDayByLang(ev.month, ev.day)
            : formatDateByLang(ev.date);
          champOptions.push({
            value: '',
            label: `${eventName} (${eventDate})`,
            disabled: true,
          });
        }
      }

      // Mantém corridas importadas que não estão vinculadas a um evento do calendário
      for (const r of seasonRaces) {
        if (usedRaceFilenames.has(r.filename)) continue;
        const raceName = r.track && r.track !== '-' ? r.track : r.filename;
        champOptions.push({
          value: r.filename,
          label: `${raceName} (${formatDateByLang(r.date)})`,
        });
      }

      const raceDropdownBar = champOptions.length
        ? `
          <div class="imported-races-bar">
            <label for="champRaceSelect">${t('imported_races')}</label>
            <select id="champRaceSelect" onchange="onChampRaceSelect()">
              ${seasonRaces.length ? '' : `<option value="">${t('none')}</option>`}
              ${champOptions.map(o => {
                const sel = o.value && o.value === selectedRace ? ' selected' : '';
                const dis = o.disabled ? ' disabled' : '';
                return `<option value="${escapeHtml(o.value)}"${sel}${dis}>${escapeHtml(o.label)}</option>`;
              }).join('')}
            </select>
            <button onclick="openSelectedRaceFromChamp()">${t('view_result')}</button>
            ${timeCardsHtml}
          </div>`
        : '';

      if (!details.standings.length) {
        cont.className = '';
        cont.innerHTML = `${raceDropdownBar}<div class="empty">${t('empty_championship_races')}</div>`;
        return;
      }

      const rows = details.standings.map((d, idx) => {
        const fullName = resolveFullDriverName(d.car_number, d.driver);
        const manufacturer = resolveManufacturer(d.car_number, d.driver);
        const highlight = isPlayerNameOrNum(d.car_number, fullName) ? 'highlight-player' : '';
        const rankClass = {
          1: 'pos-rank-1',
          2: 'pos-rank-2',
          3: 'pos-rank-3',
        }[Number(d.pos)] || '';
        return `
          <tr class="clickable-row ${highlight}"
              data-driver="${d.driver.replace(/"/g, '&quot;')}"
              data-car="${(d.car_number || '').replace(/"/g, '&quot;')}"
              data-file="${escapeHtml(driverFileForResult(d.car_number, d.driver))}"
              onclick="openDriverHistory(this)">
            <td class="${idx === 0 ? 'pos-1' : 'text-left'} ${rankClass}">${d.pos}</td>
            <td><span class="car-num">${d.car_number || '-'}</span></td>
            <td class="text-left"><div class="driver-name-cell"><span>${fullName}</span>${driverImageForResult(d.car_number, d.driver)}</div></td>
            <td class="manufacturer-cell">${manufacturerCellHtml(manufacturer)}</td>
            <td class="num-col">${d.races}</td>
            <td class="num-col"><strong>${d.points}</strong></td>
            <td class="num-col" style="color:var(--muted);">${d.pos === 1 ? t('leader') : d.gap}</td>
            <td class="num-col">${d.wins}</td>
            <td class="num-col">${d.top5}</td>
            <td class="num-col">${d.top10}</td>
            <td class="num-col">${d.poles}</td>
            <td class="num-col">${d.laps_led}</td>
            <td class="num-col">${d.laps}</td>
          </tr>`;
      }).join('');

      cont.className = '';
      cont.innerHTML = `
        ${raceDropdownBar}
        <table>
          <thead>
            <tr>
              <th class="text-left">${t('col_pos')}</th>
              <th>${t('col_num')}</th>
              <th class="text-left">${t('col_driver')}</th>
              <th class="manufacturer-cell">${t('col_manufacturer', 'FABRICANTE')}</th>
              <th class="num-col">${t('col_races')}</th>
              <th class="num-col">${t('col_pts')}</th>
              <th class="num-col">${t('col_behind')}</th>
              <th class="num-col">${t('col_wins')}</th>
              <th class="num-col">${t('col_top5')}</th>
              <th class="num-col">${t('col_top10')}</th>
              <th class="num-col">${t('col_poles')}</th>
              <th class="num-col">${t('col_led')}</th>
              <th class="num-col">${t('col_laps')}</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>`;
      loadPackedCarImages(cont);
    }

    async function openDriverHistory(rowEl) {
      if (!currentSeasonName || !rowEl) return;

      const rows = Array.from(rowEl.closest('tbody')?.querySelectorAll('tr[data-driver]') || []);
      driverHistoryItems = rows.map(row => ({
        driver: row.dataset.driver || '',
        car: row.dataset.car || '',
        file: row.dataset.file || '',
        player: row.dataset.player === 'true',
      }));
      driverHistoryIndex = rows.indexOf(rowEl);
      if (driverHistoryIndex < 0) return;
      await renderDriverHistory(driverHistoryItems[driverHistoryIndex]);
    }

    async function navigateDriverHistory(destination) {
      if (!driverHistoryItems.length || driverHistoryIndex < 0) return;
      const targetIndex = {
        first: 0,
        previous: driverHistoryIndex - 1,
        next: driverHistoryIndex + 1,
        last: driverHistoryItems.length - 1,
      }[destination];
      if (targetIndex === undefined || targetIndex < 0 || targetIndex >= driverHistoryItems.length) return;
      const previousIndex = driverHistoryIndex;
      driverHistoryIndex = targetIndex;
      const rendered = await renderDriverHistory(driverHistoryItems[driverHistoryIndex]);
      if (!rendered) {
        driverHistoryIndex = previousIndex;
        updateDriverHistoryNavigation();
      }
    }

    function updateDriverHistoryNavigation() {
      document.getElementById('btnDriverHistoryFirst').disabled = driverHistoryIndex <= 0;
      document.getElementById('btnDriverHistoryPrevious').disabled = driverHistoryIndex <= 0;
      document.getElementById('btnDriverHistoryNext').disabled = driverHistoryIndex >= driverHistoryItems.length - 1;
      document.getElementById('btnDriverHistoryLast').disabled = driverHistoryIndex >= driverHistoryItems.length - 1;
    }

    async function renderDriverHistory(item) {
      const rawDriver = item.driver;
      const carNum = item.car;
      const fullName = resolveFullDriverName(carNum, rawDriver);

      const res = await window.pywebview.api.get_driver_history(currentSeasonName, rawDriver, item.player ? carNum : '');
      if (!res || res.error || res.error_code) {
        showAlert(res ? getErrorText(res) : t('err_driver_history_load'));
        return false;
      }

      const titleEl = document.getElementById('driverHistoryTitle');
      const manufacturerImg = document.getElementById('driverHistoryManufacturer');
      const subEl = document.getElementById('driverHistorySubtitle');
      const cont = document.getElementById('driverHistoryContent');

      const manufacturer = resolveManufacturer(carNum, rawDriver);
      const manufacturerImage = MANUFACTURER_IMAGES[manufacturer];
      manufacturerImg.alt = manufacturer;
      manufacturerImg.classList.toggle('is-visible', Boolean(manufacturerImage));
      if (manufacturerImage) manufacturerImg.src = manufacturerImage;

      titleEl.innerHTML = `<span class="car-num" style="margin-right:8px;">${escapeHtml(carNum || '-')}</span>${escapeHtml(fullName)}${driverSeriesImageHtml(item.file)}`;
      loadPackedCarImages(titleEl);
      subEl.textContent = `${currentSeasonName} · ${res.races.length} ${t('col_races', 'CORRIDAS').toLowerCase()}`;

      if (!res.races.length) {
        cont.innerHTML = `<div class="empty">${t('no_session_records', 'Nenhum registro nesta sessão')}</div>`;
      } else {
        const tracks = currentSeriesData?.tracks || [];
        const rows = res.races.map(r => {
          const ev = tracks.find(tr => r.event_id && tr.event === r.event_id);
          const eventName = ev ? ev.name : (r.track || r.filename);
          const eventDate = ev ? formatMonthDayByLang(ev.month, ev.day) : formatDateByLang(r.date);
          const trackName = (ev && ev.track_name)
            ? ev.track_name
            : (r.track && r.track !== '-' ? r.track : '');
          const trackBadgeHtml = (trackName && trackName.toLowerCase() !== eventName.toLowerCase())
            ? `<div class="pilot-meta"><span class="pilot-badge">${trackName}</span></div>`
            : '';

          const fNum = parseInt(r.finish, 10);
          const sNum = parseInt(r.start, 10);
          let finishHtml = r.finish;
          if (fNum === 1) {
            finishHtml = `<span class="pos-1">${r.finish}</span>`;
          }
          if (!isNaN(fNum) && !isNaN(sNum) && sNum !== fNum) {
            const diff = sNum - fNum;
            finishHtml += `<span class="${diff > 0 ? 'gain-up' : 'gain-down'}">${diff > 0 ? '▲' : '▼'}${Math.abs(diff)}</span>`;
          }

          const ledHtml = (r.led || '').includes('*')
            ? `<span class="led-most">★ ${r.led}</span>`
            : r.led;

          const statusCls = (r.status || '').toLowerCase() === 'running' ? 'status-ok' : 'status-out';

          return `
            <tr>
              <td class="text-left"><strong>${eventName}</strong>${trackBadgeHtml}</td>
              <td>${eventDate}</td>
              <td class="num-col">${r.start}</td>
              <td class="num-col">${finishHtml}</td>
              <td class="num-col">${r.laps}</td>
              <td class="num-col">${ledHtml}</td>
              <td class="num-col"><strong>${r.points}</strong></td>
              <td class="${statusCls}">${tStatus(r.status)}</td>
            </tr>`;
        }).join('');

        cont.innerHTML = `
          <table>
            <thead>
              <tr>
                <th class="text-left">${t('col_event', 'EVENTO')}</th>
                <th>${t('col_date', 'DATA')}</th>
                <th class="num-col">${tHeader('S')}</th>
                <th class="num-col">${tHeader('F')}</th>
                <th class="num-col">${t('col_laps', 'VOLTAS')}</th>
                <th class="num-col">${t('col_led', 'LID')}</th>
                <th class="num-col">${t('col_pts', 'PTS')}</th>
                <th>${tHeader('STATUS')}</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>`;
      }

      document.getElementById('driverHistoryModal').classList.add('open');
      updateDriverHistoryNavigation();
      return true;
    }

    function closeDriverHistoryModal() {
      document.getElementById('driverHistoryModal').classList.remove('open');
    }

    async function onImportedRaceSelect() {
      const filename = document.getElementById('importedRaceSelect').value;
      const champSel = document.getElementById('champRaceSelect');
      if (champSel && champSel.value !== filename) {
        champSel.value = filename;
      }
      const cont = document.getElementById('resultsContainer');
      if (!filename || !currentSeasonName) {
        cont.className = 'empty';
        cont.innerHTML = t('empty_results_select');
        if (currentSeasonName) {
          window.pywebview.api.save_last_selection(currentSeasonName, '');
        }
        updateNavButtons();
        return;
      }

      const data = await window.pywebview.api.get_imported_race(currentSeasonName, filename);
      if (data.error || data.error_code || !data.sessions.length) {
        cont.className = 'empty';
        cont.innerHTML = getErrorText(data) || t('no_race_sessions');
        updateNavButtons();
        return;
      }

      await window.pywebview.api.save_last_selection(currentSeasonName, filename);
      loadedRaceData = data;
      const raceIdx = data.sessions.findIndex(s => s.name.toLowerCase() === 'race');
      renderRaceSession(raceIdx !== -1 ? raceIdx : 0);
      updateNavButtons();
    }

    function formatLapTime(seconds) {
      const s = Number(seconds);
      if (!isFinite(s) || s <= 0) return '-';
      const mins = Math.floor(s / 60);
      const rem = (s % 60).toFixed(3).padStart(6, '0');
      return mins > 0 ? `${mins}:${rem}` : rem;
    }

    async function renderRaceSession(index) {
      currentSessionIndex = index;
      const cont = document.getElementById('resultsContainer');
      cont.className = '';
      const data = loadedRaceData;
      const session = data.sessions[index];

      // Botões de sessão (Practice, Qualifying, Race, Penalties...)
      const pills = data.sessions.map((s, i) => `
        <button class="pill ${i === index ? 'active' : ''}" onclick="renderRaceSession(${i})">
          ${tSession(s.name)} (${s.rows.length})
        </button>`).join('');
        
      const metaTrack = data.meta.track || '-';
      const metaDate = formatDateByLang(data.meta.date);
      const weatherText = session.weather ? ` ${session.weather}` : '';

      const linkedEvent = (currentSeriesData?.tracks || []).find(
        ev => data.event_id && ev.event === data.event_id
      );
      const headerLabel = linkedEvent
        ? linkedEvent.name
        : `${metaTrack} · ${metaDate}`;
      let trackLogo = 'track_logo/default.png';
      const trackDir = linkedEvent?.track_dir || metaTrack;
      if (trackDir && trackDir !== '-') {
        try {
          const resolvedTrackLogo = await window.pywebview.api.get_track_logo(trackDir);
          if (resolvedTrackLogo) trackLogo = resolvedTrackLogo;
        } catch (error) {
          showAlert(error.message || String(error));
        }
      }
      if (loadedRaceData !== data || currentSessionIndex !== index) return;
      const headerHtml = `<div style="display:flex; align-items:center; color:var(--accent); font-size:16px;">${trackLogo ? `<img src="${trackLogo}" alt="" style="height:60px; max-width:96px; object-fit:cover; margin-right:8px;">` : ''}${headerLabel}<span style="font-size:13px; font-variant:small-caps; color:var(--muted); margin-left:8px;">${weatherText}</span></div>`;

      // Cards de estatísticas (Race Stats + Duração das Sessões da Telemetria)
      const statCards = [];
      if (session.name.toLowerCase() === 'race') {
        statCards.push(`
          <div class="stat-card">
            <div class="label">${t('ran_at', 'Corrido em:')}</div>
            <div class="value">${escapeHtml(data.display_date || data.meta?.date || '-')}</div>
          </div>`);
      }
      if (session.name.toLowerCase() === 'race' && Object.keys(data.race_stats).length) {
        for (const [k, v] of Object.entries(data.race_stats)) {
          const weatherKey = k.toLowerCase();
          if (['weather', 'clima', 'conditions', 'condition', 'temperature', 'temperatura'].includes(weatherKey)) continue;
          statCards.push(`
            <div class="stat-card">
              <div class="label">${tStat(k)}</div>
              <div class="value">${v}</div>
            </div>`);
        }
      }

      const tel = data.telemetry;
      if (tel) {
        const telSessions = tel.sessions || [];
        if (telSessions.length) {
          const sumByType = {};
          let grandTotal = 0;
          for (const ts of telSessions) {
            const label = ts.session_type || 'Session';
            const sec = Number(ts.real_seconds || ts.sim_seconds || 0);
            sumByType[label] = (sumByType[label] || 0) + sec;
            grandTotal += sec;
          }
          for (const [label, sec] of Object.entries(sumByType)) {
            statCards.push(`
              <div class="stat-card">
                <div class="label">${tSession(label)} (${t('duration', 'Duração')})</div>
                <div class="value">${formatDurationHM(sec)}</div>
              </div>`);
          }
          if (grandTotal > 0) {
            statCards.push(`
              <div class="stat-card">
                <div class="label">${t('total_time', 'Tempo Total')}</div>
                <div class="value">${formatDurationHM(grandTotal)}</div>
              </div>`);
          }
        } else if (tel.total_game_seconds > 0) {
          statCards.push(`
            <div class="stat-card">
              <div class="label">${t('total_game_time', 'Tempo no Jogo')}</div>
              <div class="value">${formatDurationHM(tel.total_game_seconds)}</div>
            </div>`);
        }
      }

      const statsHtml = statCards.length ? `<div class="stats-grid">${statCards.join('')}</div>` : '';

      if (!session.rows.length) {
        cont.innerHTML = `
          <div class="session-bar">
            <div class="session-pills">${pills}</div>
            ${headerHtml}
          </div>
          ${statsHtml}
          <div class="empty">${t('no_session_records')} (${tSession(session.name)}).</div>`;
        return;
      }

      // Mapeia o nome da sessão do HTML para o session_type do bridge
      const sNameLow = (session.name || '').toLowerCase();
      const targetTelType = sNameLow.startsWith('qualif')
        ? 'qualifying'
        : (sNameLow === 'race' ? 'race' : 'practice');

      const bestLapsByNum = {};
      let overallBestLap = Infinity;
      for (const ts of (data.telemetry?.sessions || [])) {
        const tsType = (ts.session_type || '').toLowerCase();
        const isMatch = (targetTelType === 'practice' && (tsType === 'practice' || tsType === 'testing'))
          || tsType === targetTelType;
        if (!isMatch || !ts.best_laps) continue;
        for (const [num, info] of Object.entries(ts.best_laps)) {
          const val = Number(info.best_lap || info);
          if (val > 0 && (!bestLapsByNum[num] || val < bestLapsByNum[num])) {
            bestLapsByNum[num] = val;
            if (val < overallBestLap) overallBestLap = val;
          }
        }
      }
      const hasBestLaps = Object.keys(bestLapsByNum).length > 0;

      // Mantém `headers` em inglês para o código achar as colunas certas
      const headers = session.headers.map(h => h.toUpperCase());
      const fCol = headers.indexOf('F');
      const sCol = headers.indexOf('S');
      const numCol = headers.indexOf('#');
      const driverCol = headers.indexOf('DRIVER');
      const ledCol = headers.indexOf('LED');
      const statusCol = headers.indexOf('STATUS');
      const intervalCol = headers.indexOf('INTERVAL');

      // Cabeçalho traduzido + coluna BEST LAP (quando existir na telemetria)
      const bestLapTh = hasBestLaps ? `<th>${tHeader('BEST LAP')}</th>` : '';
      const thead = `<tr>${headers.map(h => {
        const alignment = h === 'F' || h === 'DRIVER' ? ' class="text-left"' : '';
        const th = `<th${alignment}>${tHeader(h)}</th>`;
        if (h === 'DRIVER') {
          return `${th}<th class="manufacturer-cell">${t('col_manufacturer', 'FABRICANTE')}</th>`;
        }
        return th;
      }).join('')}${bestLapTh}</tr>`;

      const tbody = session.rows.map((row, idx) => {
        const carNum = numCol !== -1 ? row[numCol] : '';
        const rawDrv = driverCol !== -1 ? row[driverCol] : '';
        const fullDrv = resolveFullDriverName(carNum, rawDrv);
        const manufacturer = resolveManufacturer(carNum, rawDrv);
        const manufacturerHtml = manufacturerCellHtml(manufacturer);
        const highlight = isPlayerNameOrNum(carNum, fullDrv) ? 'highlight-player' : '';
        const lapVal = bestLapsByNum[String(carNum).trim()];
        const isOverallBestLap = lapVal && Math.abs(lapVal - overallBestLap) < 0.0005;
        const finishPosition = fCol !== -1 ? Number.parseInt(row[fCol], 10) : 0;
        const positionClass = finishPosition === 1
          ? 'pos-rank-1'
          : finishPosition === 2
            ? 'pos-rank-2'
            : finishPosition === 3
              ? 'pos-rank-3'
              : isOverallBestLap
                ? 'pos-fastest-lap'
                : '';
        
        const tds = row.map((cell, ci) => {
          if (ci === driverCol) {
            return `<td class="text-left"><div class="driver-name-cell"><span>${fullDrv}</span>${driverImageForResult(carNum, rawDrv)}</div></td><td class="manufacturer-cell">${manufacturerHtml}</td>`;
          }
          if (ci === fCol && sCol !== -1) {
            const diff = parseInt(row[sCol], 10) - parseInt(cell, 10);
            const tag = !isNaN(diff) && diff !== 0
              ? `<span class="${diff > 0 ? 'gain-up' : 'gain-down'}">${diff > 0 ? '▲' : '▼'}${Math.abs(diff)}</span>`
              : '';
            return `<td class="text-left ${idx === 0 ? 'pos-1' : ''} ${positionClass}">${cell}${tag}</td>`;
          }
          if (ci === fCol) return `<td class="${positionClass}">${cell}</td>`;
          if (ci === sCol) return `<td class="col-compact">${cell}</td>`;
          if (ci === numCol) return `<td><span class="car-num">${cell}</span></td>`;
          if (ci === intervalCol && idx === 0) return `<td>${cell} mph</td>`;
          if (ci === ledCol && cell.includes('*')) return `<td class="led-most">★ ${cell}</td>`;
          if (ci === statusCol) {
            const cls = cell.toLowerCase() === 'running' ? 'status-ok' : 'status-out';
            return `<td class="${cls}">${tStatus(cell)}</td>`;
          }
          return `<td>${cell}</td>`;
        }).join('');

        let bestLapTd = '';
        if (hasBestLaps) {
          bestLapTd = `<td${isOverallBestLap ? ' class="led-most"' : ''}>${lapVal ? formatLapTime(lapVal) : '-'}</td>`;
        }
        return `<tr class="${highlight}">${tds}${bestLapTd}</tr>`;
      }).join('');

      cont.innerHTML = `
        <div class="session-bar">
          <div class="session-pills">${pills}</div>
          ${headerHtml}
        </div>
        ${statsHtml}
        <table><thead>${thead}</thead><tbody>${tbody}</tbody></table>`;
      loadPackedCarImages(cont);
    }

    async function selectFolder() {
      const data = await window.pywebview.api.select_game_folder();
      if (!data) return;
      if (data.error || data.error_code) {
        showAlert(getErrorText(data));
        return;
      }
      currentGameData = data;
      setText('settingsGamePath', data.game_dir);
      populateGameExeSelect();
      if (currentSeasonName) {
        await loadSeasonDetails(currentSeasonName);
      }
    }

    function renderSeriesData(data, refreshDependentViews = true) {
      if (!data || data.error || data.error_code) return;

      currentSeriesData = data;
      driverNameMap = data.name_map || { by_num_and_short: {}, by_short: {}, by_num: {} };
      driverManufacturerMap = buildDriverManufacturerMap(data.drivers);
      document.getElementById('sumDrivers').textContent = data.drivers.length;

      // Bloco da aba "Pilotos Ativos"
      const dCont = document.getElementById('driversContainer');
      if (data.drivers.length === 0) {
        dCont.className = 'empty';
        dCont.innerHTML = t('empty_drivers_none');
      } else {
        dCont.className = '';
        const playerCar = (currentPlayerInfo.selected_car_file || '').toLowerCase();
        const rows = data.drivers.map(d => {
          const isPlayer = playerCar && d.file.toLowerCase() === playerCar;
          const displayName = (isPlayer && currentPlayerInfo.player_full_name)
            ? currentPlayerInfo.player_full_name
            : d.full_name;
          return `
            <tr class="clickable-row ${isPlayer ? 'highlight-player' : ''}"
              data-driver="${escapeHtml(d.full_name || '')}"
              data-car="${escapeHtml(d.car_number || '')}"
              data-file="${escapeHtml(d.file || '')}"
              data-player="${Boolean(isPlayer)}"
              onclick="openDriverHistory(this)">
              <td class="text-left"><span class="car-num">${d.car_number.trim() || '-'}</span></td>
              <td class="text-left"><div class="driver-name-cell"><span>${displayName}</span>${driverImageHtml(d.file)}</div></td>
              <td class="manufacturer-cell">${manufacturerCellHtml(getDriverManufacturer(d))}</td>
              <td class="text-left">${d.team_name || '-'}</td>
              <td class="text-left">${d.sponsor || '-'}</td>
              <td style="color:var(--muted);">${d.file}</td>
            </tr>`;
        }).join('');

        dCont.innerHTML = `
          <table>
            <thead>
              <tr>
                <th class="text-left">${t('col_num')}</th>
                <th class="text-left">${t('col_driver')}</th>
                <th class="manufacturer-cell">${t('col_manufacturer', 'FABRICANTE')}</th>
                <th class="text-left">${t('col_team')}</th>
                <th class="text-left">${t('col_sponsor')}</th>
                <th>${t('col_car_file')}</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>`;
        loadPackedCarImages(dCont);
      }

      // Bloco da aba "Calendário"
      const tCont = document.getElementById('tracksContainer');
      if (data.tracks.length === 0) {
        tCont.className = 'empty';
        tCont.innerHTML = t('empty_tracks_none');
        hideTrackTooltipNow();
      } else {
        tCont.className = '';
        renderTracksCalendar();
      }

      updateNextRaceBanner();
      if (refreshDependentViews) rerenderLoadedViews();
    }

    function getTracksCalendarLocale() {
      const map = {
        'pt-BR': 'pt-BR',
        'en-US': 'en-US',
        'es-ES': 'es-ES',
        'zh-CN': 'zh-CN',
        'hi-IN': 'hi-IN',
        'ar': 'ar',
        'fr-FR': 'fr-FR',
      };
      return map[currentLang] || 'pt-BR';
    }

    function capitalizeCalendarLabel(text) {
      const value = String(text || '');
      return value ? value.charAt(0).toUpperCase() + value.slice(1) : value;
    }

    function getTracksMonthName(month, year) {
      try {
        const name = new Intl.DateTimeFormat(getTracksCalendarLocale(), { month: 'long' })
          .format(new Date(year || 2024, month - 1, 1));
        return capitalizeCalendarLabel(name);
      } catch (e) {
        const fallback = ['Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho', 'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro'];
        return fallback[month - 1] || String(month);
      }
    }

    function getTracksWeekdayLabels() {
      const fallback = ['Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom'];
      try {
        const fmt = new Intl.DateTimeFormat(getTracksCalendarLocale(), { weekday: 'short' });
        return Array.from({ length: 7 }, (_, i) => {
          const d = new Date(2024, 0, 1 + i); // 2024-01-01 é segunda-feira
          return capitalizeCalendarLabel(fmt.format(d)).replace(/\.$/, '');
        });
      } catch (e) {
        return fallback;
      }
    }

    function getTracksCalendarData() {
      const tracks = currentSeriesData?.tracks || [];
      const racesByEvent = new Map();
      for (const r of (currentSeasonDetails?.races || [])) {
        if (r.event_id) racesByEvent.set(r.event_id, r);
      }
      const completedSet = new Set(racesByEvent.keys());
      const monthsMap = new Map();
      tracks.forEach((tr, i) => {
        const month = parseInt(tr.month, 10);
        const day = parseInt(tr.day, 10);
        if (!(month >= 1 && month <= 12) || !(day >= 1 && day <= 31)) return;
        if (!monthsMap.has(month)) monthsMap.set(month, new Map());
        const daysMap = monthsMap.get(month);
        if (!daysMap.has(day)) daysMap.set(day, []);
        daysMap.get(day).push({
          tr,
          round: i + 1,
          done: completedSet.has(tr.event),
          race: racesByEvent.get(tr.event) || null,
        });
      });
      const activeMonths = [...monthsMap.keys()].sort((a, b) => a - b);
      let year = Number(currentSeasonDetails?.year || currentSeriesData?.season?.year || 0);
      if (!year) {
        const match = String(currentSeasonName || currentSeriesData?.season?.name || '').match(/\b(19|20)\d{2}\b/);
        year = match ? Number(match[0]) : new Date().getFullYear();
      }
      return { tracks, completedSet, monthsMap, activeMonths, year };
    }

    function renderTracksCalendar() {
      if (!document.getElementById('tracksContainer')) return;
      if (tracksCalendarView === 'month') renderTracksMonthView();
      else renderTracksYearView();
    }

    function renderTracksYearView() {
      const cont = document.getElementById('tracksContainer');
      if (!cont) return;
      const data = getTracksCalendarData();
      if (!data.activeMonths.length) return;

      const weekdayHtml = getTracksWeekdayLabels()
        .map(label => `<span>${escapeHtml(label)}</span>`)
        .join('');

      const monthsHtml = data.activeMonths.map(month => {
        const daysMap = data.monthsMap.get(month);
        const monthName = getTracksMonthName(month, data.year);
        const firstOffset = (new Date(data.year, month - 1, 1).getDay() + 6) % 7;
        const totalDays = new Date(data.year, month, 0).getDate();
        let raceCount = 0;
        let cells = '';
        for (let day = 1; day <= totalDays; day++) {
          const evs = daysMap.get(day) || [];
          raceCount += evs.length;
          let cls = 'cal-mini-day';
          let countHtml = '';
          let dayHoverAttrs = '';
          if (evs.length) {
            const allDone = evs.every(e => e.done);
            cls += allDone ? ' has-race completed' : ' has-race pending';
            if (evs.length > 1) countHtml = `<span class="cal-mini-count">${evs.length}</span>`;
            dayHoverAttrs = ` data-event="${escapeHtml(evs[0].tr.event)}" onmouseenter="showTrackTooltip(event, this.dataset.event)" onmouseleave="scheduleHideTrackTooltip()"`;
          }
          const startColStyle = (day === 1 && firstOffset > 0)
            ? ` style="grid-column-start:${firstOffset + 1};"`
            : '';
          cells += `<div class="${cls}"${startColStyle}${dayHoverAttrs}>${day}${countHtml}</div>`;
        }
        return `
          <div class="cal-year-month" role="button" tabindex="0" onclick="openTracksMonth(${month})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();openTracksMonth(${month});}">
            <div class="cal-year-month-head">
              <span class="cal-year-month-name">${escapeHtml(monthName)}</span>
              <span class="cal-month-count">${escapeHtml(formatRaceCount(raceCount))}</span>
            </div>
            <div class="cal-mini-weekdays">${weekdayHtml}</div>
            <div class="cal-mini-days">${cells}</div>
          </div>`;
      }).join('');

      const totalRaces = data.tracks.length;
      cont.innerHTML = `
        <div class="cal-year-toolbar">
          <div class="cal-year-title">${escapeHtml(String(data.year))}</div>
          <span class="cal-month-count">${escapeHtml(formatRaceCount(totalRaces))}</span>
        </div>
        <div class="cal-year-grid">${monthsHtml}</div>`;
      hideTrackTooltipNow();
    }

    function renderTracksMonthView() {
      const cont = document.getElementById('tracksContainer');
      if (!cont) return;
      const data = getTracksCalendarData();
      if (!data.activeMonths.length) return;
      if (!data.activeMonths.includes(tracksCalendarMonth)) {
        tracksCalendarMonth = data.activeMonths[0];
      }

      const month = tracksCalendarMonth;
      const monthIdx = data.activeMonths.indexOf(month);
      const prevMonth = monthIdx > 0 ? data.activeMonths[monthIdx - 1] : null;
      const nextMonth = monthIdx < data.activeMonths.length - 1 ? data.activeMonths[monthIdx + 1] : null;
      const daysMap = data.monthsMap.get(month);
      const monthName = getTracksMonthName(month, data.year);
      const weekdayLabels = getTracksWeekdayLabels();
      const firstOffset = (new Date(data.year, month - 1, 1).getDay() + 6) % 7;
      const totalDays = new Date(data.year, month, 0).getDate();
      const cells = [];

      for (let i = 0; i < firstOffset; i++) cells.push('<div class="cal-month-cell empty"></div>');
      for (let day = 1; day <= totalDays; day++) {
        const evs = daysMap.get(day) || [];
        const eventsHtml = evs.map(ev => {
          const statusCls = ev.done ? 'completed' : 'pending';
          const shortName = ev.tr.db_track || ev.tr.track_name || ev.tr.track_dir || '-';
          const label = `#${ev.round} ${shortName}`;
          const data = ev.race || {};
          let resultHtml = '';
          if (ev.done) {
            const winnerName = data.winner
              ? resolveFullDriverName(data.winner_car_number || '', data.winner)
              : '-';
            resultHtml = `
              <div class="cal-month-event-result">
                <div class="cal-month-event-winner">1° - ${escapeHtml(winnerName)}</div>
                <div class="cal-month-event-date">${escapeHtml(data.display_date || data.meta?.date || data.date || '-')}</div>
              </div>`;
          }
          return `<div class="cal-month-event ${statusCls}" data-event="${escapeHtml(ev.tr.event)}" onclick="openCalendarCardModal(this.dataset.event)" onmouseenter="showTrackTooltip(event, this.dataset.event)" onmouseleave="scheduleHideTrackTooltip()">${escapeHtml(label)}</div>${resultHtml}`;
        }).join('');
        cells.push(`
          <div class="cal-month-cell${evs.length ? ' has-race' : ''}">
            <div class="cal-month-daynum">${day}</div>
            <div class="cal-month-events">${eventsHtml}</div>
          </div>`);
      }
      const trailing = (7 - ((firstOffset + totalDays) % 7)) % 7;
      for (let i = 0; i < trailing; i++) cells.push('<div class="cal-month-cell empty"></div>');

      const prevLabel = t('cal_month_prev', 'Anterior');
      const nextLabel = t('cal_month_next', 'Próximo');
      const backLabel = t('cal_back_annual', 'Voltar à Visão Anual');
      const prevMonthName = prevMonth ? getTracksMonthName(prevMonth, data.year) : '';
      const nextMonthName = nextMonth ? getTracksMonthName(nextMonth, data.year) : '';

      cont.innerHTML = `
        <div class="cal-month-toolbar">
          <button class="cal-back-btn" onclick="backToTracksYearView()">← ${escapeHtml(backLabel)}</button>
          <div class="cal-month-nav">
            <button class="cal-nav-btn" onclick="stepTracksMonth(-1)" ${prevMonth === null ? 'disabled' : ''} title="${escapeHtml(prevMonthName)}">◀ ${escapeHtml(prevLabel)}</button>
            <div class="cal-month-title">${escapeHtml(monthName)} ${escapeHtml(String(data.year))}</div>
            <button class="cal-nav-btn" onclick="stepTracksMonth(1)" ${nextMonth === null ? 'disabled' : ''} title="${escapeHtml(nextMonthName)}">${escapeHtml(nextLabel)} ▶</button>
          </div>
          <span class="cal-month-count"></span>
        </div>
        <div class="cal-month-weekdays">${weekdayLabels.map(label => `<div>${escapeHtml(label)}</div>`).join('')}</div>
        <div class="cal-month-grid">${cells.join('')}</div>`;
      hideTrackTooltipNow();
    }

    function openTracksMonth(month) {
      tracksCalendarView = 'month';
      tracksCalendarMonth = Number(month) || null;
      hideTrackTooltipNow();
      renderTracksCalendar();
    }

    function backToTracksYearView() {
      tracksCalendarView = 'year';
      hideTrackTooltipNow();
      renderTracksYearView();
    }

    function stepTracksMonth(delta) {
      const data = getTracksCalendarData();
      if (!data.activeMonths.length) return;
      const currentIdx = data.activeMonths.indexOf(tracksCalendarMonth);
      const nextIdx = currentIdx === -1 ? 0 : currentIdx + delta;
      if (nextIdx < 0 || nextIdx >= data.activeMonths.length) return;
      tracksCalendarMonth = data.activeMonths[nextIdx];
      hideTrackTooltipNow();
      renderTracksMonthView();
    }

    function findTrackByEvent(eventId) {
      return (currentSeriesData?.tracks || []).find(tr => tr.event === eventId) || null;
    }

    function getTrackRoundNumber(eventId) {
      const idx = (currentSeriesData?.tracks || []).findIndex(tr => tr.event === eventId);
      return idx >= 0 ? idx + 1 : 0;
    }

    function isTrackEventCompleted(eventId) {
      return (currentSeasonDetails?.races || []).some(r => r.event_id === eventId);
    }

    function buildWeatherBadges(w) {
      const directions = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
      const badges = w
        ? `<span class="cal-badge">${escapeHtml(String(w.temperature))} °F</span><span class="cal-badge">${escapeHtml(w.weather_conditions === 0 ? t('weather_clear') : t('weather_cloudy'))}</span><span class="cal-badge">${directions[w.wind_direction]}</span><span class="cal-badge">${escapeHtml(String(w.wind_speed))} mph</span>`
        : `<span class="cal-badge err">${escapeHtml(t('weather_no_data'))}</span>`;
      return `<div class="cal-weather-badges">${badges}</div>`;
    }

    function buildTrackCalCardHtml(tr, round, isDone, options = {}) {
      const cardCls = isDone ? 'cal-card completed' : 'cal-card pending';
      const trackTitle = tr.db_track || tr.track_name || tr.track_dir || '-';
      const monthDay = formatMonthDayByLang(tr.month, tr.day);
      const logoHtml = tr.track_dir
        ? `<div class="cal-card-logo-wrap"><img class="cal-card-logo" data-track-logo="${escapeHtml(tr.track_dir)}" alt=""></div>`
        : '';

      const metaBadges = [];
      if (tr.track_length) metaBadges.push(`<span class="cal-badge">${escapeHtml(tr.track_length)}</span>`);
      if (tr.max_starters) metaBadges.push(`<span class="cal-badge">${escapeHtml(tr.max_starters)} ${t('track_cars', 'Carros')}</span>`);
      if (tr.speed_limit_mph) metaBadges.push(`<span class="cal-badge">${escapeHtml(tr.speed_limit_mph)} MPH</span>`);
      const cardClickAttr = options.clickable
        ? ` onclick="openCalendarCardModal(this.dataset.event)"`
        : '';
      const linkedRace = (currentSeasonDetails?.races || []).find(r => r.event_id === tr.event && r.filename);
      const resultButton = options.showResult && linkedRace
        ? `<button class="primary cal-card-result" onclick="event.stopPropagation(); openCalendarTrackResult(this.closest('.cal-card').dataset.event)">${escapeHtml(t('view_result'))}</button>`
        : '';

      return `
        <div class="${cardCls}" data-event="${escapeHtml(tr.event)}"${cardClickAttr}>
          <div class="cal-card-top">
            <div class="cal-card-track">${escapeHtml(trackTitle)}</div>
            <span class="cal-card-index">#${round}</span>
          </div>
          ${logoHtml}
          <div class="cal-card-event-row">
            <div class="cal-card-event">${escapeHtml(tr.name)}</div>
            <span class="cal-card-event-date">${monthDay}</span>
          </div>
          <div class="cal-card-badges">
            <span class="cal-badge">${escapeHtml(tr.laps)} ${t('cal_laps_badge', 'voltas')}</span>
            ${metaBadges.join('')}
          </div>
          ${buildWeatherBadges(tr.weather)}
          ${resultButton}
        </div>`;
    }

    function hydrateTrackLogos(root) {
      if (!root) return;
      root.querySelectorAll('img[data-track-logo]').forEach(async img => {
        const dir = img.dataset.trackLogo;
        if (!dir) return;
        const logo = await fetchTrackLogoCached(dir);
        if (logo) img.src = logo;
      });
    }

    function positionTrackTooltip(tip, clientX, clientY) {
      const margin = 8;
      const gap = 20;
      const tipRect = tip.getBoundingClientRect();
      const x = Number.isFinite(clientX) ? clientX : window.innerWidth / 2;
      const y = Number.isFinite(clientY) ? clientY : window.innerHeight / 2;
      const spaceRight = window.innerWidth - margin - (x + gap);
      const spaceLeft = x - gap - margin;
      let left;
      if (spaceRight >= tipRect.width) {
        left = x + gap;
      } else if (spaceLeft >= tipRect.width) {
        left = x - gap - tipRect.width;
      } else if (spaceRight >= spaceLeft) {
        left = window.innerWidth - margin - tipRect.width;
      } else {
        left = margin;
      }
      if (left < margin) left = margin;
      if (left + tipRect.width > window.innerWidth - margin) {
        left = Math.max(margin, window.innerWidth - tipRect.width - margin);
      }
      let top = y - tipRect.height / 2;
      if (top < margin) top = margin;
      if (top + tipRect.height > window.innerHeight - margin) {
        top = Math.max(margin, window.innerHeight - tipRect.height - margin);
      }
      tip.style.left = `${Math.round(left)}px`;
      tip.style.top = `${Math.round(top)}px`;
    }

    function showTrackTooltip(ev, eventId) {
      const anchor = ev?.currentTarget || ev?.target;
      if (!anchor) return;
      const clientX = ev?.clientX;
      const clientY = ev?.clientY;
      hideTrackTooltipNow();
      tracksCalendarTooltipTimer = setTimeout(() => {
        const tr = findTrackByEvent(eventId);
        const tip = document.getElementById('calendarTrackTooltip');
        if (!tr || !tip) return;
        const isDone = isTrackEventCompleted(eventId);
        tip.innerHTML = buildTrackCalCardHtml(tr, getTrackRoundNumber(eventId), isDone, { clickable: true, showResult: true });
        tip.classList.add('open');
        hydrateTrackLogos(tip);
        positionTrackTooltip(tip, clientX, clientY);
      }, 180);
    }

    function scheduleHideTrackTooltip() {
      clearTimeout(tracksCalendarTooltipTimer);
      clearTimeout(tracksCalendarTooltipHideTimer);
      tracksCalendarTooltipHideTimer = setTimeout(() => hideTrackTooltipNow(), 150);
    }

    function cancelHideTrackTooltip() {
      clearTimeout(tracksCalendarTooltipHideTimer);
    }

    function hideTrackTooltipNow() {
      clearTimeout(tracksCalendarTooltipTimer);
      clearTimeout(tracksCalendarTooltipHideTimer);
      tracksCalendarTooltipTimer = null;
      tracksCalendarTooltipHideTimer = null;
      const tip = document.getElementById('calendarTrackTooltip');
      if (tip) {
        tip.classList.remove('open');
        tip.innerHTML = '';
      }
    }

    async function openCalendarTrackResult(eventId) {
      const linkedRace = (currentSeasonDetails?.races || []).find(r => r.event_id === eventId && r.filename);
      if (!linkedRace) return;
      hideTrackTooltipNow();
      document.getElementById('importedRaceSelect').value = linkedRace.filename;
      await onImportedRaceSelect();
      switchTab('results');
    }

    function buildCalendarLinkedDataHtml(linkedRace) {
      if (!linkedRace) {
        return `
          <div class="cal-detail-body">
            <div class="cal-detail-section">
              <div class="cal-detail-label">${escapeHtml(t('col_status', 'STATUS'))}</div>
              <div class="cal-detail-meta">Nenhum arquivo HTML ou telemetria vinculado a esta etapa ainda.</div>
            </div>
          </div>`;
      }

      const sections = [];
      const isTelemetryOnly = linkedRace.source === 'telemetry';
      if (!isTelemetryOnly) {
        sections.push(`
          <div class="cal-detail-section">
            <div class="cal-detail-label">Arquivo HTML Importado</div>
            <div class="cal-detail-value">${escapeHtml(linkedRace.filename || '-')}</div>
            ${linkedRace.path ? `<div class="cal-detail-meta">${escapeHtml(linkedRace.path)}</div>` : ''}
          </div>`);
      }
      if (linkedRace.telemetry_run_id || isTelemetryOnly) {
        const sessions = (linkedRace.telemetry_sessions || []).map(s => tSession(s)).join(', ');
        const duration = linkedRace.telemetry_seconds > 0 ? formatDurationHM(linkedRace.telemetry_seconds) : '';
        sections.push(`
          <div class="cal-detail-section">
            <div class="cal-detail-label">Telemetria Incorporada (telemetry_log.json)</div>
            <div class="cal-detail-value">${escapeHtml(linkedRace.telemetry_run_id || linkedRace.filename || '-')}</div>
            ${linkedRace.telemetry_started_at ? `<div class="cal-detail-meta">Início: ${escapeHtml(linkedRace.telemetry_started_at)}</div>` : ''}
            ${duration ? `<div class="cal-detail-meta">Duração: ${escapeHtml(duration)}</div>` : ''}
            ${sessions ? `<div class="cal-detail-meta">Sessões: ${escapeHtml(sessions)}</div>` : ''}
          </div>`);
      }
      return `<div class="cal-detail-body">${sections.join('')}</div>`;
    }

    function openCalendarCardModal(eventId) {
      const tr = findTrackByEvent(eventId);
      const body = document.getElementById('calendarCardModalBody');
      if (!tr || !body) return;
      hideTrackTooltipNow();
      const linkedRace = (currentSeasonDetails?.races || []).find(r => r.event_id === eventId) || null;
      body.innerHTML = buildTrackCalCardHtml(tr, getTrackRoundNumber(eventId), isTrackEventCompleted(eventId))
        + buildCalendarLinkedDataHtml(linkedRace);
      hydrateTrackLogos(body);
      document.getElementById('calendarCardModal')?.classList.add('open');
    }

    function closeCalendarCardModal() {
      document.getElementById('calendarCardModal')?.classList.remove('open');
    }

    function openCalendarEventDetail(eventId) {
      const tr = (currentSeriesData?.tracks || []).find(ev => ev.event === eventId);
      if (!tr) return;

      const linkedRace = (currentSeasonDetails?.races || []).find(r => r.event_id === eventId) || null;
      const titleEl = document.getElementById('calDetailTitle');
      const subEl = document.getElementById('calDetailSubtitle');
      const statusEl = document.getElementById('calDetailStatusBadge');
      const bodyEl = document.getElementById('calDetailBody');
      const viewBtn = document.getElementById('btnCalDetailViewResult');

      const monthDay = formatMonthDayByLang(tr.month, tr.day);

      if (titleEl) titleEl.textContent = tr.name || tr.db_track || tr.track_name || '-';
      if (subEl) subEl.textContent = `${tr.db_track || tr.track_name || tr.track_dir || '-'} · ${monthDay} · ${tr.laps} ${t('cal_laps_badge', 'voltas')}`;

      if (!linkedRace) {
        calendarDetailFilename = '';
        if (statusEl) statusEl.innerHTML = `<span class="cal-badge">${t('status_pending', 'Pendente')}</span>`;
        if (viewBtn) viewBtn.style.display = 'none';
        if (bodyEl) {
          bodyEl.innerHTML = `
            <div class="cal-detail-section">
              <div class="cal-detail-label">${t('col_status', 'STATUS')}</div>
              <div class="cal-detail-meta">Nenhum arquivo HTML ou telemetria vinculado a esta etapa ainda.</div>
            </div>`;
        }
      } else {
        calendarDetailFilename = linkedRace.filename || '';
        if (statusEl) statusEl.innerHTML = `<span class="cal-badge ok">✓ ${t('status_completed', 'Completada')}</span>`;
        if (viewBtn) viewBtn.style.display = calendarDetailFilename ? 'inline-block' : 'none';

        const isTelemetryOnly = linkedRace.source === 'telemetry';
        const sections = [];

        if (!isTelemetryOnly) {
          sections.push(`
            <div class="cal-detail-section">
              <div class="cal-detail-label">Arquivo HTML Importado</div>
              <div class="cal-detail-value">${escapeHtml(linkedRace.filename || '-')}</div>
              ${linkedRace.path ? `<div class="cal-detail-meta">${escapeHtml(linkedRace.path)}</div>` : ''}
            </div>`);
        }

        if (linkedRace.telemetry_run_id || isTelemetryOnly) {
          const sessions = (linkedRace.telemetry_sessions || []).map(s => tSession(s)).join(', ');
          const duration = linkedRace.telemetry_seconds > 0 ? formatDurationHM(linkedRace.telemetry_seconds) : '';
          sections.push(`
            <div class="cal-detail-section">
              <div class="cal-detail-label">Telemetria Incorporada</div>
              <div class="cal-detail-value">${escapeHtml(linkedRace.telemetry_run_id || linkedRace.filename || '-')}</div>
              ${linkedRace.telemetry_started_at ? `<div class="cal-detail-meta">Início: ${escapeHtml(linkedRace.telemetry_started_at)}</div>` : ''}
              ${duration ? `<div class="cal-detail-meta">Duração: ${escapeHtml(duration)}</div>` : ''}
              ${sessions ? `<div class="cal-detail-meta">Sessões: ${escapeHtml(sessions)}</div>` : ''}
            </div>`);
        }

        if (bodyEl) bodyEl.innerHTML = sections.join('');
      }

      document.getElementById('calendarDetailModal').classList.add('open');
    }

    function closeCalendarDetailModal() {
      document.getElementById('calendarDetailModal').classList.remove('open');
    }

    async function openResultFromCalendarDetail() {
      if (!calendarDetailFilename) return;
      closeCalendarDetailModal();
      document.getElementById('importedRaceSelect').value = calendarDetailFilename;
      await onImportedRaceSelect();
      switchTab('results');
    }
