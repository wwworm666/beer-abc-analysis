/* node --test tests/test_explorer_view.mjs */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const box = vm.createContext({ window: {} });
for (const name of ['view', 'grid']) {
    vm.runInContext(readFileSync(new URL('../static/js/explorer/' + name + '.js', import.meta.url), 'utf8'), box);
}
const { ExplorerView: View, ExplorerGrid: Grid } = box.window;
const plain = x => JSON.parse(JSON.stringify(x));
const measures = ['a', 'b', 'c', 'd'];
const field = id => ({ id, name: id });
function cube(keys) {
    return {
        fields: { columns: ['day', 'store', 'shift'].map(field), measures: measures.map(field) },
        columns: keys, warnings: []
    };
}

test('three levels, asymmetric overrides, null and empty are different members', () => {
    const data = cube([[null, 'A', 1], [null, 'A'], [null], ['', 'B', 0], ['', 'B'], [''], ['C', 'X', 1]]);
    const state = { columnDepth: 1, visibleMeasures: ['d', 'b'], columnExpanded: { '[null]': true } };
    let view = Grid.project(data, state);
    assert.deepEqual(plain(view.columns), [1, 2, 5, 6]); // no subtotal for C, keep the full branch
    assert.deepEqual(plain(view.measures), [1, 3]);
    assert.equal(view.groups.get('[null]'), true);
    assert.equal(view.groups.get('[""]'), false);
    state.columnExpanded['[null,"A"]'] = true;
    view = Grid.project(data, state);
    assert.deepEqual(plain(view.columns), [0, 1, 2, 5, 6]);
    assert.deepEqual(plain(Grid.project(data, {}).columns), [0, 1, 2, 3, 4, 5, 6]);
});

test('wide report starts compact and explicit all stays all across rebuild', () => {
    const state = { measures, columns: ['day', 'store'], rows: ['group', 'dish'] };
    const data = cube(Array.from({ length: 10 }, (_, n) => [n]));
    View.reset(state);
    View.restore(state, data);
    assert.equal(state.columnDepth, 1);
    assert.deepEqual(plain(state.visibleMeasures), ['a']);
    state.columnDepth = 2;
    state.visibleMeasures = measures;
    View.restore(state, data, View.config(state));
    assert.deepEqual(plain(state.visibleMeasures), measures);
    assert.equal(state.columnDepth, 2);
    const small = cube([[1], [2]]);
    View.restore(state, small);
    assert.equal(state.visibleMeasures, null);
});

test('layout edit keeps sorting tied to its ID, clears only paths on changed axes', () => {
    const sort = { type: 'measure', dir: -1, measure: 'c', column: ['26'] };
    const before = { rows: ['A', 'B', 'C'], columns: ['day', 'store'], measures,
        view: { sort, row_depth: 2, column_depth: 1, visible_measures: ['c'],
            expanded: [{ path: ['ЕДА'], open: false }, { path: ['ЕДА', 'x'], open: true }],
            column_expanded: [{ path: ['26'], open: true }] } };
    const state = { ...before, barField: 'auto', rows: ['A', 'X', 'C'], measures: ['c', 'a', 'b'] };
    const adapted = View.adapt(before, state);
    assert.deepEqual(plain(adapted.expanded), [{ path: ['ЕДА'], open: false }]);
    assert.deepEqual(plain(adapted.column_expanded), before.view.column_expanded);
    assert.deepEqual(plain(adapted.sort), sort);
    View.restore(state, cube([['24'], ['26']]), adapted);
    assert.deepEqual(plain(state.sort), { type: 'measure', dir: -1, m: 0, col: 1 });
    assert.equal(View.adapt(before, { ...state, columns: ['store'] }).sort, null);
    assert.equal(View.adapt(before, { ...state, measures: ['a'] }).sort, null);
    const list = View.adapt(before, { ...state, measures: [], listOnly: true });
    assert.deepEqual(plain(list), { bar_field: 'auto', shares: 'none', sort: null });
});

test('only/exclude retain the value, include/exclude semantics, max count and last remaining selection', () => {
    const only = x => plain(View.quickFilter('field', x, null, 'only', 2));
    const exclude = (x, filter) => plain(View.quickFilter('field', x, filter, 'exclude', 2));
    for (const x of [null, '', 'null', 0, '0', 'CODE', '__proto__']) {
        assert.deepEqual(only(x), { field: 'field', op: 'in', values: [x] });
    }
    assert.deepEqual(exclude(null, { op: 'in', values: [null, ''] }).values, ['']);
    assert.deepEqual(exclude(0, { op: 'in', values: ['0', '1'] }).values, ['1']);
    assert.ok(exclude('ЕДА', only('ЕДА')).error);
    const except = exclude('ЕДА');
    assert.deepEqual(except, { field: 'field', op: 'not_in', values: ['ЕДА'] });
    assert.deepEqual(exclude('ЕДА', except), except);
    assert.ok(exclude('Б', exclude('А', except)).error);
});
