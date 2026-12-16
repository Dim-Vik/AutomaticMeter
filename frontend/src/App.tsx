import { useCallback, useEffect, useMemo, useState } from 'react';
import { api } from './api';
import type { Meter, Reading, Summary, SimulatorState, Tariff, TariffMode } from './types';

type Tab = 'home' | 'readings' | 'simulator' | 'reminders' | 'settings' | 'services';
type Theme = 'light' | 'dark';
type TariffDraft = Pick<Tariff, 'code' | 'name' | 'rate' | 'time_from' | 'time_to'>;

const money = (value: number | null | undefined) => value == null ? '—' : new Intl.NumberFormat('uk-UA', { style: 'currency', currency: 'UAH' }).format(value);
const number = (value: number | null | undefined) => value == null ? '—' : new Intl.NumberFormat('uk-UA', { maximumFractionDigits: 3 }).format(value);
const dateTime = (value?: string | null) => {
  if (!value) return 'Ще немає даних';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat('uk-UA', { dateStyle: 'short', timeStyle: 'short' }).format(date);
};
const defaultTariffs = (mode: TariffMode): TariffDraft[] => {
  if (mode === 'single') return [{ code: 'T1', name: 'Загальний тариф', rate: 4.32, time_from: '', time_to: '' }];
  if (mode === 'dual') return [
    { code: 'T1', name: 'День', rate: 4.32, time_from: '07:00', time_to: '23:00' },
    { code: 'T2', name: 'Ніч', rate: 2.16, time_from: '23:00', time_to: '07:00' },
  ];
  return [
    { code: 'T1', name: 'Пік', rate: 4.32, time_from: '', time_to: '' },
    { code: 'T2', name: 'Напівпік', rate: 3.24, time_from: '', time_to: '' },
    { code: 'T3', name: 'Ніч', rate: 2.16, time_from: '', time_to: '' },
  ];
};

function App() {
  const [tab, setTab] = useState<Tab>('home');
  const [theme, setTheme] = useState<Theme>(() => (localStorage.getItem('am-theme') as Theme) || 'light');
  const [meters, setMeters] = useState<Meter[]>([]);
  const [meter, setMeter] = useState<Meter | null>(null);
  const [readings, setReadings] = useState<Reading[]>([]);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [simulator, setSimulator] = useState<SimulatorState | null>(null);
  const [simSpeed, setSimSpeed] = useState(60);
  const [simAppliances, setSimAppliances] = useState<Record<string, number>>({ 'Освітлення': 120, 'Холодильник': 150, 'Телевізор': 100, 'Електрочайник': 0 });
  const [simBusy, setSimBusy] = useState(false);
  const [serverOnline, setServerOnline] = useState(false);
  const [loading, setLoading] = useState(true);
  const [savingTariffs, setSavingTariffs] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [lastChecked, setLastChecked] = useState<Date | null>(null);
  const [draftMode, setDraftMode] = useState<TariffMode>('single');
  const [draftTariffs, setDraftTariffs] = useState<TariffDraft[]>(defaultTariffs('single'));
  const [historyExpanded, setHistoryExpanded] = useState(false);
  const [navHidden, setNavHidden] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [health, meterList] = await Promise.all([api.health(), api.meters()]);
      const selectedMeter = meterList[0] || null;
      setServerOnline(health.status === 'online');
      setMeters(meterList);
      setMeter((previous) => previous && selectedMeter && JSON.stringify(previous) === JSON.stringify(selectedMeter) ? previous : selectedMeter);
      if (selectedMeter) {
        const [history, stats, sim] = await Promise.all([api.readings(selectedMeter.id), api.summary(selectedMeter.id), api.simulator(selectedMeter.id)]);
        setReadings(history);
        setSummary(stats);
        setSimulator(sim);
        setSimSpeed(sim.speed);
        setSimAppliances(sim.appliances);
      } else {
        setReadings([]);
        setSummary(null);
      }
      setError('');
      setLastChecked(new Date());
    } catch (err) {
      setServerOnline(false);
      setError(err instanceof Error ? err.message : 'Не вдалося отримати дані');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 5000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('am-theme', theme);
  }, [theme]);

  useEffect(() => {
    let previousY = window.scrollY;
    const handleScroll = () => {
      const currentY = window.scrollY;
      if (currentY < 80 || currentY < previousY - 4) setNavHidden(false);
      else if (currentY > previousY + 4 && currentY > 120) setNavHidden(true);
      previousY = currentY;
    };
    window.addEventListener('scroll', handleScroll, { passive: true });
    return () => window.removeEventListener('scroll', handleScroll);
  }, []);

  useEffect(() => {
    setNavHidden(false);
  }, [tab]);

  useEffect(() => {
    if (!meter) return;
    setDraftMode(meter.tariff_mode);
    setDraftTariffs(meter.tariffs.map(({ code, name, rate, time_from, time_to }) => ({
      code, name, rate, time_from: time_from || '', time_to: time_to || '',
    })));
  }, [meter]);

  const latest = readings[0];
  const isTestData = latest ? ['test', 'frontend', 'simulation'].includes(latest.source) : false;
  const title = useMemo(() => ({
    home: 'Ваші лічильники', readings: 'Показники', simulator: 'Тестування лічильника', reminders: 'Нагадування',
    settings: 'Налаштування', services: 'Послуги',
  }[tab]), [tab]);

  const changeMode = (mode: TariffMode) => {
    setDraftMode(mode);
    setDraftTariffs(defaultTariffs(mode));
    setSuccess('');
  };

  const updateDraft = (index: number, field: keyof TariffDraft, value: string | number) => {
    setDraftTariffs((items) => items.map((item, i) => i === index ? { ...item, [field]: value } : item));
  };

  const saveTariffs = async () => {
    if (!meter) return;
    if (draftTariffs.some((item) => !item.code.trim() || !item.name.trim() || !Number.isFinite(Number(item.rate)) || Number(item.rate) < 0)) {
      setError('Перевір назви, коди та ціни тарифів.');
      return;
    }
    setSavingTariffs(true);
    setError('');
    setSuccess('');
    try {
      const updated = await api.saveTariffs(meter.id, draftMode, draftTariffs.map((item) => ({
        ...item, code: item.code.trim().toUpperCase(), name: item.name.trim(), rate: Number(item.rate),
        time_from: item.time_from || null, time_to: item.time_to || null,
      })));
      setMeter(updated);
      setMeters((items) => items.map((item) => item.id === updated.id ? updated : item));
      const stats = await api.summary(updated.id);
      setSummary(stats);
      setSuccess('Тарифну конфігурацію збережено. Нові показники потрібно передавати з відповідним кодом тарифу.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не вдалося зберегти тарифи');
    } finally {
      setSavingTariffs(false);
    }
  };

  const runSimulatorAction = async (action: 'start' | 'stop' | 'reset') => {
    if (!meter) return;
    setSimBusy(true);
    setError('');
    try {
      const result = action === 'start' ? await api.startSimulator(meter.id)
        : action === 'stop' ? await api.stopSimulator(meter.id)
        : await api.resetSimulator(meter.id);
      setSimulator(result);
      await refresh();
      setSuccess(action === 'start' ? 'Симулятор запущено.' : action === 'stop' ? 'Симулятор призупинено.' : 'Історію симуляції очищено. Попередні показники збережено.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не вдалося керувати симулятором');
    } finally {
      setSimBusy(false);
    }
  };

  const saveSimulatorConfig = async () => {
    if (!meter) return;
    setSimBusy(true);
    try {
      const result = await api.configureSimulator(meter.id, simSpeed, simAppliances);
      setSimulator(result);
      setSuccess('Параметри симуляції збережено.');
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не вдалося зберегти параметри');
    } finally {
      setSimBusy(false);
    }
  };

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand-mark">АМ</div>
        <div className="topbar-copy"><span className="eyebrow">AUTOMATICMETER</span><h1>{title}</h1></div>
        <button className="avatar" aria-label="Профіль" onClick={() => setTab('settings')}>БА</button>
      </header>

      <main className="content">
        {error && <div className="notice notice-error"><span>!</span><div><strong>Потрібна увага</strong><p>{error}</p><button className="text-button" onClick={() => void refresh()}>Спробувати знову</button></div></div>}
        {success && <div className="notice notice-success"><span>✓</span><div><strong>{success}</strong></div></div>}

        {tab === 'home' && <>
          <p className="greeting">Доброго дня!</p>
          <section className="bill-card">
            <div className="bill-card-top"><span>Орієнтовна вартість за останній інтервал</span><span className="live-dot" /></div>
            <div className="bill-amount">{money(summary?.cost)}</div>
            <p className="bill-note">Попередній розрахунок за налаштованими тарифами. Це не офіційний рахунок постачальника.</p>
            <button className="button button-accent" onClick={() => setTab('services')}>Переглянути послуги</button>
          </section>

          <div className="section-heading"><h2>Показники зараз</h2><button className="text-button" onClick={() => setTab('readings')}>Усі показники</button></div>
          <section className="service-list">
            <article className="service-card">
              <div className="service-icon electricity">⚡</div>
              <div className="service-info"><strong>{meter?.name || 'Електроенергія'}</strong><span>{latest ? `Оновлено ${dateTime(latest.created_at)}` : 'Очікуємо перше зчитування'}</span></div>
              <div className="service-value">{number(summary?.current_total)}<small>{meter?.unit || 'кВт·год'}</small></div>
            </article>
            <article className="service-card service-muted"><div className="service-icon water">◆</div><div className="service-info"><strong>Вода</strong><span>Лічильник ще не підключено</span></div><div className="service-value">—<small>м³</small></div></article>
            <article className="service-card service-muted"><div className="service-icon gas">♨</div><div className="service-info"><strong>Газ</strong><span>Лічильник ще не підключено</span></div><div className="service-value">—<small>м³</small></div></article>
          </section>

          {summary?.tariffs?.length ? <section className="tariff-mini-list">
            <div className="section-heading"><h2>Тарифні зони</h2><span className="source-tag">{meter?.tariff_mode === 'single' ? '1 тариф' : meter?.tariff_mode === 'dual' ? '2 тарифи' : 'Багато тарифів'}</span></div>
            {summary.tariffs.map((item) => <article className="tariff-mini" key={item.code}><div><strong>{item.name}</strong><span>{item.code} · {money(item.rate)} / {meter?.unit}</span></div><b>{number(item.current)} <small>{meter?.unit}</small></b></article>)}
          </section> : null}

          <section className="connection-card">
            <div className="connection-row"><span className={`status-pill ${serverOnline ? 'status-online' : 'status-offline'}`}><i />{serverOnline ? 'Сервер доступний' : 'Немає зв’язку із сервером'}</span><span className="sync-time">Перевірено: {lastChecked ? dateTime(lastChecked.toISOString()) : '—'}</span></div>
            <p>{isTestData ? 'Зараз відображаються тестові або симульовані записи. ESP32 ще не підключено.' : latest ? `Джерело останнього запису: ${latest.source}` : 'Після підключення лічильника тут з’являться автоматичні показники.'}</p>
            <button className="text-button" onClick={() => void refresh()}>{loading ? 'Оновлення…' : 'Оновити дані ↻'}</button>
          </section>
          <div className="section-heading"><h2>Споживання за останній інтервал</h2></div>
          <section className="summary-grid">
            <div className="summary-tile"><span>Загальне споживання</span><strong>{summary?.consumption == null ? '—' : `${number(summary.consumption)} ${meter?.unit || ''}`}</strong></div>
            <div className="summary-tile"><span>Орієнтовна вартість</span><strong>{money(summary?.cost)}</strong></div>
          </section>
        </>}

        {tab === 'readings' && <>
          <p className="page-intro">Накопичувальні показники зберігаються окремо для кожної тарифної зони.</p>
          <section className="reading-highlight"><span>Загальний накопичений показник</span><strong>{number(summary?.current_total)} <small>{meter?.unit || 'кВт·год'}</small></strong><p>{meter?.name || 'Лічильник'} · {meter?.tariff_mode === 'single' ? 'однотарифний' : meter?.tariff_mode === 'dual' ? 'двозонний' : 'багатотарифний'}</p></section>

          <div className="section-heading"><h2>Показники за тарифами</h2><button className="text-button" onClick={() => void refresh()}>Оновити ↻</button></div>
          <div className="tariff-reading-list">
            {(summary?.tariffs || []).map((item) => <article className="tariff-reading-card" key={item.code}>
              <div className="tariff-reading-top"><div><strong>{item.name}</strong><span>{item.code} · {money(item.rate)} / {meter?.unit}</span></div><b>{number(item.current)} <small>{meter?.unit}</small></b></div>
              <div className="tariff-reading-stats"><span>Попередній: <b>{number(item.previous)}</b></span><span>Спожито: <b>{item.consumption == null ? '—' : `${number(item.consumption)} ${meter?.unit}`}</b></span><span>Вартість: <b>{money(item.cost)}</b></span></div>
              {item.status === 'reset_detected' && <p className="field-hint error-text">Показник менший за попередній. Перевірте заміну або скидання лічильника.</p>}
              {item.status === 'waiting_for_readings' && <p className="field-hint">Для розрахунку споживання потрібні щонайменше два зчитування цього тарифу.</p>}
              <p className="field-hint">Останнє зчитування: {dateTime(item.last_reading_at)}</p>
            </article>)}
          </div>

          <section className="settings-card tariff-config">
            <h2>Налаштування тарифної системи</h2>
            <p className="muted">Оберіть тип лічильника та налаштуйте назви, коди й ціни тарифів. Значення цін демонстраційні — внесіть тарифи зі свого договору.</p>
            <label className="field-label" htmlFor="tariff-mode">Тип тарифікації</label>
            <select id="tariff-mode" className="form-control" value={draftMode} onChange={(event) => changeMode(event.target.value as TariffMode)}>
              <option value="single">Однотарифний — 1 зона</option>
              <option value="dual">Двозонний — 2 зони</option>
              <option value="multi">Багатотарифний — 2–8 зон</option>
            </select>
            <div className="tariff-edit-list">
              {draftTariffs.map((item, index) => <div className="tariff-edit-card" key={`${draftMode}-${index}`}>
                <div className="tariff-edit-heading"><strong>Тариф {index + 1}</strong><span>{item.code}</span></div>
                <label className="field-label">Код</label>
                <input className="form-control" value={item.code} maxLength={12} onChange={(event) => updateDraft(index, 'code', event.target.value.toUpperCase())} />
                <label className="field-label">Назва зони</label>
                <input className="form-control" value={item.name} maxLength={40} onChange={(event) => updateDraft(index, 'name', event.target.value)} />
                <label className="field-label">Ціна за одиницю (₴)</label>
                <input className="form-control" type="number" min="0" step="0.0001" value={item.rate} onChange={(event) => updateDraft(index, 'rate', Number(event.target.value))} />
                {draftMode !== 'single' && <div className="time-fields"><div><label className="field-label">Початок зони</label><input className="form-control" type="time" value={item.time_from || ''} onChange={(event) => updateDraft(index, 'time_from', event.target.value)} /></div><div><label className="field-label">Кінець зони</label><input className="form-control" type="time" value={item.time_to || ''} onChange={(event) => updateDraft(index, 'time_to', event.target.value)} /></div></div>}
              </div>)}
            </div>
            {draftMode === 'multi' && <button className="button button-secondary" disabled={draftTariffs.length >= 8} onClick={() => setDraftTariffs((items) => [...items, { code: `T${items.length + 1}`, name: `Зона ${items.length + 1}`, rate: 0, time_from: '', time_to: '' }])}>＋ Додати тариф</button>}
            {draftMode === 'multi' && draftTariffs.length > 2 && <button className="text-button remove-tariff" onClick={() => setDraftTariffs((items) => items.slice(0, -1))}>Видалити останній тариф</button>}
            <button className="button button-primary" disabled={savingTariffs} onClick={() => void saveTariffs()}>{savingTariffs ? 'Збереження…' : 'Зберегти тарифну конфігурацію'}</button>
          </section>

          <div className="section-heading history-heading"><h2>Історія зчитувань <span className="history-count">{readings.length}</span></h2>{readings.length > 5 && <button className="text-button" onClick={() => setHistoryExpanded((value) => !value)}>{historyExpanded ? 'Згорнути ↑' : 'Показати всі ↓'}</button>}</div>
          {readings.length ? <div className="history-list">{(historyExpanded ? readings : readings.slice(0, 5)).map((item) => <article className="history-item" key={item.id}><div className="history-icon">⚡</div><div className="history-copy"><strong>{number(item.value)} {item.unit} · {item.tariff_code}</strong><span>{dateTime(item.created_at)}</span></div><span className="source-tag">{item.source === 'esp32' ? 'ESP32' : item.source === 'simulation' ? 'Симуляція' : 'Тест'}</span></article>)}</div> : <div className="empty-state"><div className="empty-symbol">⌁</div><h3>Показників ще немає</h3><p>Коли лічильник буде підключено, автоматичні зчитування з’являться тут.</p></div>}
          {readings.length > 5 && <p className="field-hint history-hint">{historyExpanded ? `Показано всі ${readings.length} записів.` : `Показано 5 останніх із ${readings.length}.`}</p>}
        </>}

        {tab === 'simulator' && <>
          <p className="page-intro">Імітуйте роботу лічильника до підключення ESP32. Споживання розраховується за потужністю приладів і реальною тривалістю роботи з урахуванням прискорення.</p>
          <section className="reading-highlight">
            <span>Загальна потужність увімкнених приладів</span>
            <strong>{number(simulator?.total_watts ?? Object.values(simAppliances).reduce((sum, watts) => sum + watts, 0))} <small>Вт</small></strong>
            <p>{simulator?.enabled ? 'Симуляція активна — показники автоматично зростають.' : 'Симуляція призупинена.'}</p>
          </section>
          <section className="settings-card">
            <div className="section-heading"><h2>Поточні показники симуляції</h2><span className="source-tag">SIMULATION</span></div>
            {(meter?.tariffs || []).map((tariff) => <article className="tariff-mini" key={tariff.code}><div><strong>{tariff.name}</strong><span>{tariff.code}</span></div><b>{number(simulator?.totals?.[tariff.code] ?? summary?.tariffs.find((item) => item.code === tariff.code)?.current ?? 0)} <small>{meter?.unit}</small></b></article>)}
            <p className="field-hint">Ці записи позначаються джерелом simulation і не є даними реального ESP32.</p>
            <div className="theme-options">
              <button className="button button-primary" disabled={simBusy || simulator?.enabled} onClick={() => void runSimulatorAction('start')}>▶ Запустити</button>
              <button className="button button-secondary" disabled={simBusy || !simulator?.enabled} onClick={() => void runSimulatorAction('stop')}>Ⅱ Пауза</button>
              <button className="button button-secondary" disabled={simBusy} onClick={() => void runSimulatorAction('reset')}>↻ Скинути</button>
            </div>
          </section>
          <section className="settings-card">
            <h2>Швидкість симуляції</h2>
            <p className="muted">1× — реальний час; 60× — одна хвилина симуляції за секунду реального часу.</p>
            <label className="field-label" htmlFor="sim-speed">Прискорення: {simSpeed}×</label>
            <input id="sim-speed" className="form-control" type="range" min="1" max="600" step="1" value={simSpeed} onChange={(event) => setSimSpeed(Number(event.target.value))} />
            <div className="section-heading"><h2>Побутові прилади</h2></div>
            {Object.entries(simAppliances).map(([name, watts]) => <div className="tariff-edit-card" key={name}>
              <div className="tariff-edit-heading"><strong>{name}</strong><span>{watts > 0 ? 'Увімкнено' : 'Вимкнено'}</span></div>
              <label className="field-label">Потужність (Вт)</label>
              <input className="form-control" type="number" min="0" max="10000" step="10" value={watts} onChange={(event) => setSimAppliances((items) => ({ ...items, [name]: Math.max(0, Math.min(10000, Number(event.target.value))) }))} />
            </div>)}
            <p className="field-hint">Встановіть 0 Вт, щоб вимкнути прилад. Потужності можна змінювати для демонстрації різних сценаріїв.</p>
            <button className="button button-primary" disabled={simBusy} onClick={() => void saveSimulatorConfig()}>{simBusy ? 'Збереження…' : 'Зберегти параметри'}</button>
          </section>
          <section className="connection-card"><strong>Як працює симуляція</strong><p>Сервер зберігає час останнього оновлення. Після повернення до застосунку він обчислить спожиту енергію за час відсутності. Для двозонного лічильника нове споживання відноситься до тарифу за поточним часом і налаштованими межами зон.</p></section>
        </>}

        {tab === 'reminders' && <div className="empty-state"><div className="empty-symbol">♧</div><h2>Нагадування</h2><p>Тут будуть нагадування про передавання показників, оплату рахунків та щомісячні звіти. Налаштуємо їх на наступному етапі.</p></div>}
        {tab === 'services' && <><p className="page-intro">Керуйте комунальними послугами в одному місці.</p><div className="service-detail"><div className="service-icon electricity">⚡</div><div><strong>Електроенергія</strong><p>Показники зберігаються окремо за тарифними зонами. Передавання до оператора та офіційні рахунки ще не інтегровані.</p></div></div><div className="service-detail"><div className="service-icon water">◆</div><div><strong>Вода</strong><p>Можна буде додати однотарифний або багатотарифний лічильник.</p></div></div><div className="service-detail"><div className="service-icon gas">♨</div><div><strong>Газ</strong><p>Можна буде додати однотарифний або багатотарифний лічильник.</p></div></div></>}
        {tab === 'settings' && <><p className="page-intro">Налаштуйте вигляд застосунку.</p><section className="settings-card"><h2>Тема інтерфейсу</h2><div className="theme-options"><button className={theme === 'light' ? 'theme-choice selected' : 'theme-choice'} onClick={() => setTheme('light')}>Світла</button><button className={theme === 'dark' ? 'theme-choice selected' : 'theme-choice'} onClick={() => setTheme('dark')}>Темна</button></div><p className="muted">Вибір теми зберігається на цьому пристрої.</p></section><section className="settings-card"><h2>Підключені лічильники</h2>{meters.map((item) => <p className="muted" key={item.id}>{item.name} · {item.tariffs.length} тариф(и) · {item.unit}</p>)}</section><section className="settings-card"><h2>Про AutomaticMeter</h2><p className="muted">Прототип дистанційного моніторингу комунальних лічильників.</p><p className="muted">Версія 0.3.0 · Симулятор лічильника та універсальна тарифна система</p></section></>}
      </main>

      <nav className={`bottom-nav${navHidden ? ' bottom-nav-hidden' : ''}`} aria-label="Основна навігація">
        {([['home', '⌂', 'Головна'], ['readings', '▥', 'Показники'], ['simulator', '⚙', 'Тест'], ['reminders', '♧', 'Нагадування'], ['settings', '☷', 'Налаштування'], ['services', '▣', 'Послуги']] as [Tab, string, string][]).map(([id, icon, label]) => <button key={id} className={tab === id ? 'nav-item active' : 'nav-item'} onClick={() => setTab(id)}><span className="nav-icon">{icon}</span><span>{label}</span></button>)}
      </nav>
    </div>
  );
}

export default App;
