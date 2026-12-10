import { useMemo, type ReactNode } from 'react'
import { DataGrid, sortRows, useSort, type GridCol, type GridRow } from './DataGrid'
import { MaxBackdrop, MaxButton, useMaximize } from './layout'
import { Card, cx } from './ui'
import { fmtComp, fmtInt } from '../lib/format'
import type { ColType, Table } from '../lib/types'

/** Linhas de uma seção {columns, rows} como objetos. */
export function rowsOf(sec: Table | undefined, filter?: (r: Record<string, any>) => boolean): Record<string, any>[] {
  if (!sec) return []
  const out = sec.rows.map((r) => Object.fromEntries(sec.columns.map((c, j) => [c, r[j]])))
  return filter ? out.filter(filter) : out
}

export function gridOf(sec: Table | undefined, labels: Record<string, string>, rows: Record<string, any>[],
  opts: { hide?: Set<string>; widths?: Record<string, number>; render?: Record<string, (r: GridRow) => ReactNode>; types?: Record<string, ColType> } = {}) {
  if (!sec) return { columns: [] as GridCol[], rows: [] as GridRow[] }
  const hide = opts.hide ?? new Set<string>()
  const columns: GridCol[] = sec.columns.filter((c) => !hide.has(c)).map((c, i) => ({
    key: c, label: labels[c] ?? c,
    type: (opts.types?.[c] ?? (c === 'line_no' || c === 'file_id' ? 'text' : sec.types[sec.columns.indexOf(c)])) as ColType,
    width: opts.widths?.[c] ?? (/(descr|desc_compl|verificacao|txt_compl|grupo|natureza|item)$/.test(c) ? 260 : c === 'competencia' ? 100 : c === 'cnpj_filial' ? 150 : undefined),
    sticky: i === 0, render: opts.render?.[c] ?? (c === 'competencia' ? (r: GridRow) => fmtComp(r.cells.competencia) : undefined),
  }))
  return { columns, rows: rows.map((r, i) => ({ id: r.chave ?? `${r.file_id ?? ''}:${r.line_no ?? i}:${i}`, cells: r })) }
}

export function totalsOf(cols: GridCol[], rows: GridRow[]) {
  const o: Record<string, number> = {}
  cols.forEach((c) => { if (c.type === 'money') o[c.key] = rows.reduce((a, r) => a + (Number(r.cells[c.key]) || 0), 0) })
  return o
}

export function GridCard({ title, sub, grid, totals, selectedId, onSelect, actions, empty, className }:
  { title: ReactNode; sub?: ReactNode; grid: { columns: GridCol[]; rows: GridRow[] }; totals?: boolean; selectedId?: string | null; onSelect?: (r: GridRow) => void; actions?: ReactNode; empty?: string; className?: string }) {
  const mx = useMaximize()
  const [sort, toggleSort] = useSort(null)
  const tot = useMemo(() => (totals && grid.rows.length > 1 ? totalsOf(grid.columns, grid.rows) : null), [grid, totals])
  return (
    <>
      <MaxBackdrop on={mx.on} onClose={mx.toggle} />
      <Card className={cx('flex min-h-0 flex-col', className, mx.cls)}>
        <div className="flex flex-wrap items-center gap-2 border-b px-4 py-2">
          <span className="text-[13px] font-semibold">{title}</span>
          <span className="text-[12px] text-muted">{fmtInt(grid.rows.length)} linha(s){sub ? <> · {sub}</> : null}</span>
          <div className="flex-1" />{actions}<MaxButton on={mx.on} onClick={mx.toggle} size="icon-sm" />
        </div>
        <div className="min-h-0 flex-1 p-2">
          <DataGrid columns={grid.columns} rows={sortRows(grid.rows, sort)} totals={tot} dense rowHeight={32} sort={sort} onSort={toggleSort}
            selectedId={selectedId} onSelect={onSelect} emptyText={empty ?? 'Nenhum registro'} />
        </div>
      </Card>
    </>
  )
}
