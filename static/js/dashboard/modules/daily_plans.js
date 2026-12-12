/**
 * Модуль «Планы по дням»
 * Подневная разбивка месячного плана + редактирование веса дня (праздник, закрытый день).
 * Источник данных — единый канонический расчёт на бэкенде (core/day_weights.py).
 */

import { state } from '../core/state.js';
import { getDailyBreakdown, setDayWeight, resetDayWeight } from '../core/api.js';
import { formatMoney, formatValue } from '../core/utils.js';
import { venueNames } from '../core/bars.js';

// Ключ -> имя бара из таблицы баров сайта (core/bars.js); 'all' — «Все заведения».
const VENUE_NAMES = venueNames();

class DailyPlansViewer {
    constructor() {
        this.initialized = false;
        this.currentPayload = null;
        this.editingDate = null;
    }

    init() {
        if (this.initialized) return;
        this.cacheElements();
        this.setupEventListeners();
        this.initialized = true;
    }

    cacheElements() {
        // Бар и месяц/год — глобальные (верхний бар), локальных селектов больше нет.
        this.venueLabel = document.getElementById('daily-venue-label');
        this.loadingState = document.getElementById('daily-loading');
        this.noDataState = document.getElementById('daily-no-data');
        this.tableContainer = document.getElementById('daily-table-container');
        this.tableBody = document.getElementById('daily-table-body');
        this.footer = document.getElementById('daily-validation-footer');
        this.baseRate = document.getElementById('daily-base-rate');
        this.sumValue = document.getElementById('daily-sum-value');
        this.monthlyValue = document.getElementById('daily-monthly-value');
        this.sumCheck = document.getElementById('daily-sum-check');

        // Модалка веса дня
        this.modal = document.getElementById('day-weight-edit-modal');
        this.modalDate = document.getElementById('day-weight-modal-date');
        this.weightInput = document.getElementById('day-weight-input');
        this.modalCloseBtn = document.getElementById('day-weight-close-btn');
        this.cancelBtn = document.getElementById('day-weight-cancel-btn');
        this.resetBtn = document.getElementById('day-weight-reset-btn');
        this.saveBtn = document.getElementById('day-weight-save-btn');
    }

    setupEventListeners() {
        // Переключение подвкладок Месячные / По дням
        document.querySelectorAll('.plans-subtab-btn').forEach(btn => {
            btn.addEventListener('click', () => this.switchSubtab(btn));
        });

        // Бар и период — глобальные (верхняя панель). Перегружаем, когда подвкладка
        // активна. Подписка на periodChanged, а не на monthChanged: смена месяц->год
        // при том же месяце начала (январь) события monthChanged не даёт, а показывать
        // при этом подневную разбивку января нельзя.
        state.subscribe((event) => {
            if ((event === 'venueChanged' || event === 'periodChanged') && this.isDailyActive()) {
                this.loadData();
            }
        });

        // Модалка
        this.modalCloseBtn?.addEventListener('click', () => this.closeModal());
        this.cancelBtn?.addEventListener('click', () => this.closeModal());
        this.saveBtn?.addEventListener('click', () => this.saveWeight());
        this.resetBtn?.addEventListener('click', () => this.resetWeightFromModal());

        // Кнопки-пресеты веса дня
        document.querySelectorAll('.day-weight-preset').forEach(btn => {
            btn.addEventListener('click', () => {
                if (this.weightInput) this.weightInput.value = btn.getAttribute('data-weight');
            });
        });

        // Делегирование кликов по кнопкам строк таблицы
        this.tableBody?.addEventListener('click', (e) => {
            const editBtn = e.target.closest('[data-edit-date]');
            if (editBtn) {
                this.openModal(editBtn.getAttribute('data-edit-date'));
                return;
            }
            const resetBtn = e.target.closest('[data-reset-date]');
            if (resetBtn) {
                this.resetDay(resetBtn.getAttribute('data-reset-date'));
            }
        });
    }

    switchSubtab(btn) {
        const target = btn.getAttribute('data-subtab');
        document.querySelectorAll('.plans-subtab-btn').forEach(b => {
            b.classList.toggle('active', b === btn);
        });
        document.querySelectorAll('.plans-sub-content').forEach(c => {
            c.classList.toggle('active', c.id === target);
        });
        if (target === 'plans-sub-daily') {
            this.loadData();
        }
    }

    isDailyActive() {
        const el = document.getElementById('plans-sub-daily');
        return !!(el && el.classList.contains('active'));
    }

    _venue() {
        return state.currentVenue || 'all';
    }

    async loadData() {
        if (!this.isDailyActive()) return;

        // Подневная разбивка существует только для месяца. На годовой гранулярности
        // показывать разбивку января, подписав её годом, — врать; показываем пустое
        // состояние с подсказкой.
        if (state.currentPeriod?.granularity === 'year') {
            this.showNoData('Выберите месяц: подневная разбивка считается для одного месяца.');
            return;
        }

        const venue = this._venue();
        const year = state.currentYear ? String(state.currentYear) : null;
        const month = state.currentMonth ? parseInt(state.currentMonth, 10) : null;
        if (!year || !month) return;

        this.showLoading();
        try {
            const payload = await getDailyBreakdown(venue, year, month);
            this.currentPayload = payload;
            this.displayData(payload);
        } catch (error) {
            console.error('[DAILY] Ошибка загрузки разбивки:', error);
            state.addMessage('error', 'Не удалось загрузить подневную разбивку: ' + error.message);
            this.showNoData();
        }
    }

    displayData(payload) {
        const venueName = VENUE_NAMES[payload.venue] || payload.venue;
        const suffix = payload.editable ? '' : ' — агрегат (только просмотр)';
        this.venueLabel.textContent = `Заведение: ${venueName}${suffix}`;

        // Нет месячного плана — показываем заглушку
        if (!payload.days || !payload.days.length || !payload.monthly_revenue) {
            this.showNoData();
            return;
        }

        // Рендер строк. maxPlan — для масштаба мини-бара (самый крупный день = полный бар).
        this.tableBody.innerHTML = '';
        const maxPlan = payload.days.reduce((m, d) => Math.max(m, d.daily_plan || 0), 0);
        payload.days.forEach(day => {
            this.tableBody.appendChild(this.createDayRow(day, payload.editable, maxPlan));
        });

        // Футер-валидация
        // Базовая ставка = месячный план / сумма весов месяца (план дня = ставка x вес).
        // Для агрегата «Все заведения» month_weight = null (сумма точек) — ставку не показываем.
        if (this.baseRate) {
            const mw = payload.month_weight || 0;
            this.baseRate.textContent = mw > 0 ? formatMoney(payload.monthly_revenue / mw) : '—';
        }
        this.sumValue.textContent = formatMoney(payload.daily_sum);
        this.monthlyValue.textContent = formatMoney(payload.monthly_revenue);
        if (payload.sum_check) {
            this.sumCheck.textContent = 'Совпадает: Да';
            this.sumCheck.className = 'daily-check ok';
        } else {
            this.sumCheck.textContent = 'Совпадает: Нет';
            this.sumCheck.className = 'daily-check bad';
        }

        this.showTable();
    }

    createDayRow(day, editable, maxPlan) {
        const tr = document.createElement('tr');
        if (day.weekday === 4 || day.weekday === 5) tr.classList.add('weekend-day');
        // Новый бар: дни до открытия весят 0 и не правятся (сервер: before_opening).
        const beforeOpening = Boolean(day.before_opening);
        if (day.is_override && !beforeOpening) tr.classList.add('override-day');

        const weightText = day.weight == null ? '—' : String(day.weight);
        const weightCls = day.is_override && !beforeOpening ? 'daily-weight is-override' : 'daily-weight';
        const tag = beforeOpening ? '<span class="daily-tag">до открытия</span>'
            : (day.is_override ? '<span class="daily-tag">особый</span>' : '');

        let actionHtml = '<span class="daily-muted">—</span>';
        if (editable && !beforeOpening) {
            actionHtml = `<button class="btn btn-secondary btn-day" data-edit-date="${day.date}">Изменить</button>`;
            if (day.is_override) {
                actionHtml += `<button class="btn btn-secondary btn-day" data-reset-date="${day.date}">Сброс</button>`;
            }
        }

        // Сумма + мини-бар: ширина = доля дня от самого крупного дня месяца.
        const plan = day.daily_plan || 0;
        const pct = maxPlan > 0 ? Math.round((plan / maxPlan) * 100) : 0;
        const planCell = `
            <div class="daily-plan-cell">
                <span class="daily-plan-amount">${formatValue(plan, 'money')}</span>
                <span class="daily-plan-track"><span class="daily-plan-fill" style="width: ${pct}%"></span></span>
            </div>`;

        tr.innerHTML = `
            <td class="metric-name">${this.formatDate(day.date)}</td>
            <td>${day.weekday_name}</td>
            <td class="daily-weight-col"><span class="${weightCls}">${weightText}</span>${tag}</td>
            <td class="value-col">${planCell}</td>
            <td class="value-col daily-action-col">${actionHtml}</td>
        `;
        return tr;
    }

    formatDate(dateString) {
        const [year, month, day] = dateString.split('-');
        return `${day}.${month}.${year}`;
    }

    // --- модалка веса дня ---

    openModal(dateStr) {
        if (!this.currentPayload) return;
        const day = this.currentPayload.days.find(d => d.date === dateStr);
        if (!day) return;
        this.editingDate = dateStr;
        this.modalDate.textContent = `${this.formatDate(dateStr)} (${day.weekday_name})`;
        this.weightInput.value = day.weight != null ? day.weight : '';
        this.modal.classList.remove('hidden');
    }

    closeModal() {
        this.modal.classList.add('hidden');
        this.editingDate = null;
    }

    async saveWeight() {
        if (!this.editingDate) return;
        const weight = parseFloat(this.weightInput.value);
        if (isNaN(weight) || weight < 0) {
            state.addMessage('error', 'Вес дня должен быть числом не меньше 0');
            return;
        }
        const venue = this._venue();
        const year = String(state.currentYear);
        const month = parseInt(state.currentMonth, 10);
        try {
            const payload = await setDayWeight(venue, year, month, this.editingDate, weight);
            this.currentPayload = payload;
            this.displayData(payload);
            state.addMessage('success', `Вес дня ${this.formatDate(this.editingDate)} сохранён`);
            this.closeModal();
        } catch (error) {
            state.addMessage('error', 'Не удалось сохранить вес дня: ' + error.message);
        }
    }

    async resetWeightFromModal() {
        if (!this.editingDate) return;
        await this.resetDay(this.editingDate);
        this.closeModal();
    }

    async resetDay(dateStr) {
        const venue = this._venue();
        const year = String(state.currentYear);
        const month = parseInt(state.currentMonth, 10);
        try {
            const payload = await resetDayWeight(venue, year, month, dateStr);
            this.currentPayload = payload;
            this.displayData(payload);
            state.addMessage('success', `Вес дня ${this.formatDate(dateStr)} сброшен к умолчанию`);
        } catch (error) {
            state.addMessage('error', 'Не удалось сбросить вес дня: ' + error.message);
        }
    }

    // --- состояния отображения ---

    showLoading() {
        this.loadingState?.classList.remove('hidden');
        this.noDataState?.classList.add('hidden');
        this.tableContainer?.classList.add('hidden');
        this.footer?.classList.add('hidden');
    }

    /**
     * @param {string} [reason] — заменяет текст-объяснение в пустом состоянии;
     *        без аргумента возвращается штатное «план на месяц не задан».
     */
    showNoData(reason) {
        this.loadingState?.classList.add('hidden');
        this.noDataState?.classList.remove('hidden');
        this.tableContainer?.classList.add('hidden');
        this.footer?.classList.add('hidden');

        const text = this.noDataState?.querySelector('p');
        if (text) {
            text.textContent = reason || 'Для выбранного заведения и месяца план не задан. '
                + 'Задайте месячный план на вкладке «Месячные».';
        }
    }

    showTable() {
        this.loadingState?.classList.add('hidden');
        this.noDataState?.classList.add('hidden');
        this.tableContainer?.classList.remove('hidden');
        this.footer?.classList.remove('hidden');
    }
}

export const dailyPlansViewer = new DailyPlansViewer();
