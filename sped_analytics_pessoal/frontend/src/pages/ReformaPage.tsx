import { Building2, CalendarRange, FileSpreadsheet, Info, Landmark, Percent, RotateCcw, Scale, SlidersHorizontal, TrendingDown, TrendingUp, Wallet } from 'lucide-react'
import { Fragment, useCallback, useEffect, useMemo, useState } from 'react'
import { toast } from 'sonner'
import type { GridRow } from '../components/DataGrid'
import { FilterButton, MultiList } from '../components/FilterBar'
import { IndexBanner } from '../components/IndexBanner'
import { CollapseToggle, MaxBackdrop, MaxButton, SidePanel, useCollapsed, useMaximize } from '../components/layout'
import { GridCard, gridOf, rowsOf } from '../components/SectionGrid'
import { Badge, Button, Card, Checkbox, Empty, Kpi, Progress, Segmented, Select, Spinner, Switch, Tip, cx } from '../components/ui'
import { api } from '../lib/api'
import { runExport } from '../lib/exporting'
import { fmtBRL, fmtCnpj, fmtComp, fmtMoney } from '../lib/format'
import { REFORMA_PARAMS, useApp } from '../lib/store'
import type { ReformaParams, ReformaState, Table } from '../lib/types'

interface Overview { filiais: { cnpj: string; nome: string; uf: string; competencias: string[] }[]; competencias: string[]; saidas: { sem_linhas: number } }
interface Result {
  pronto: boolean; vazio?: boolean; frac?: number; msg?: string; error?: string | null
  params?: ReformaParams; kpis?: Record<string, any>; labels?: Record<string, string>; ms?: number
  mensal?: Table; filiais?: Table; cfops?: Table
  atual?: { tem_efd: boolean; tem_ipi: boolean; empresas_efd: string[] }
}

const TABS = [
  { value: 'mensal', label: 'Hoje × simulado, mês a mês' }, { value: 'cfop', label: 'Operações por CFOP' },
  { value: 'filial', label: 'Por filial' }, { value: 'ncm', label: 'Por NCM' }, { value: 'premissas', label: 'Premissas e limites' },
]
const pctFmt = new Intl.NumberFormat('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 })

function useDebounced<T>(v: T, ms: number): T {
  const [d, setD] = useState(v)
  useEffect(() => { const t = setTimeout(() => setD(v), ms); return () => clearTimeout(t) }, [v, ms])
  return d
}

export function ReformaPage() {
  const { state, set, dataVersion } = useApp()
  const rs = state.reforma
  const upd = useCallback((p: Partial<ReformaState>) => set((s) => ({ reforma: { ...s.reforma, ...p } })), [set])
  const setParam = useCallback((p: Partial<ReformaParams>) => set((s) => ({ reforma: { ...s.reforma, params: { ...s.reforma.params, ...p } } })), [set])
  const [ov, setOv] = useState<Overview | null>(null)
  const [res, setRes] = useState<Result | null>(null)
  const [loading, setLoading] = useState(false)
  const [tick, setTick] = useState(0)
  useEffect(() => { api.get<Overview>('/api/reforma/overview').then(setOv).catch((e) => toast.error(e.message)) }, [dataVersion])
  const body = useMemo(() => ({ filiais: rs.filiais, comp_ini: rs.comp_ini, comp_fim: rs.comp_fim, params: rs.params, cfops: rs.cfops }),
    [rs.filiais, rs.comp_ini, rs.comp_fim, rs.params, rs.cfops])
  const dbody = useDebounced(body, 350)
  const key = JSON.stringify(dbody) + dataVersion
  useEffect(() => {
    let alive = true
    setLoading(true)
    api.post<Result>('/api/reforma/simular', dbody).then((r) => { if (alive) setRes(r) }).catch((e) => toast.error(e.message)).finally(() => alive && setLoading(false))
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, tick])
  // base de saídas sendo montada: tenta de novo até ficar pronta
  useEffect(() => {
    if (!res || res.pronto || res.error) return
    const t = setTimeout(() => setTick((x) => x + 1), 1200)
    return () => clearTimeout(t)
  }, [res])
  const [kpiCollapsed, setKpiCollapsed] = useCollapsed('reforma-kpis', false)

  if (ov && ov.filiais.length === 0) {
    return (
      <div className="p-5"><Card><Empty icon={<Scale className="h-6 w-6" />} title="Nenhum SPED Fiscal importado">
        A simulação usa as entradas e saídas já importadas. Importe os arquivos na tela <button className="font-medium text-accent underline" onClick={() => set({ page: 'arquivos' })}>Arquivos</button>.
      </Empty></Card></div>
    )
  }
  const comps = ov?.competencias ?? []
  const filOpts = (ov?.filiais ?? []).map((e) => [e.cnpj, `${e.nome} · ${e.uf}`] as [string, string])
  const k = res?.pronto && !res.vazio ? res.kpis! : null
  const meses = Math.max(1, k?.meses ?? 1)
  const f = rs.visao === 'mes' ? 1 / meses : rs.visao === 'ano' ? 12 / meses : 1
  const sufixo = rs.visao === 'mes' ? ' (média mensal)' : rs.visao === 'ano' ? ' (12 meses)' : ''
  const sc = (v: number | undefined | null) => (v == null ? null : v * f)
  const p = rs.params

  return (
    <div className="flex h-full min-h-0 gap-3 overflow-hidden p-3 tall:p-5">
      <SidePanel id="reforma-params" title="Parâmetros" defaultWidth={290} min={250} max={420}>
        <Params p={p} setParam={setParam} onReset={() => upd({ params: REFORMA_PARAMS, cfops: {} })} />
      </SidePanel>
      <div className="flex min-w-0 flex-1 flex-col gap-2 overflow-auto tall:gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <FilterButton icon={<Building2 className="h-4 w-4" />} label="Filial" count={rs.filiais.length}
            summary={rs.filiais.length === 1 ? (filOpts.find((e) => e[0] === rs.filiais[0])?.[1] ?? fmtCnpj(rs.filiais[0])) : rs.filiais.length ? `${rs.filiais.length} filiais` : undefined}>
            <MultiList options={filOpts} value={rs.filiais} onChange={(v) => upd({ filiais: v })} format={fmtCnpj} />
          </FilterButton>
          <div className="flex h-[34px] items-center gap-1 rounded-lg border bg-panel pl-2 pr-0.5 text-[12.5px]">
            <CalendarRange className="h-4 w-4 text-muted" />
            <Select className="border-0" value={rs.comp_ini || ''} onChange={(e) => upd({ comp_ini: e.target.value || undefined })}>
              <option value="">Início</option>{comps.map((c) => <option key={c} value={c}>{fmtComp(c)}</option>)}
            </Select>
            <span className="text-muted">a</span>
            <Select className="border-0" value={rs.comp_fim || ''} onChange={(e) => upd({ comp_fim: e.target.value || undefined })}>
              <option value="">Fim</option>{comps.map((c) => <option key={c} value={c}>{fmtComp(c)}</option>)}
            </Select>
          </div>
          <Tip content="Como mostrar os indicadores: soma do período selecionado, média por mês ou projeção para 12 meses (média mensal × 12)">
            <div><Segmented value={rs.visao} onChange={(v) => upd({ visao: v })} options={[{ value: 'periodo', label: 'Período' }, { value: 'mes', label: 'Média/mês' }, { value: 'ano', label: '12 meses' }]} /></div>
          </Tip>
          <div className="flex-1" />
          {loading ? <Spinner /> : k && <span className="text-[12px] text-muted">{k.meses} mês(es) · {res?.ms} ms</span>}
          <CollapseToggle collapsed={kpiCollapsed} onToggle={() => setKpiCollapsed(!kpiCollapsed)} label="indicadores" />
          <Button variant="primary" icon={<FileSpreadsheet className="h-4 w-4" />} disabled={!k} onClick={() => runExport('/api/export/reforma', body, 'Excel da simulação')}>Excel</Button>
        </div>

        <IndexBanner tipo="ICMS_IPI" />
        {res && !res.pronto && (
          <Card className="flex flex-col items-center gap-3 px-6 py-10">
            {res.error ? <div className="max-w-lg text-[12.5px] text-bad">{res.error}</div> : (
              <>
                <div className="text-[13.5px] font-semibold">Montando a base de saídas do SPED Fiscal…</div>
                <Progress value={Math.max(0.03, res.frac ?? 0)} className="h-2 w-[320px]" />
                <div className="text-[12.5px] text-muted">{res.msg || 'Iniciando…'} · {Math.round((res.frac ?? 0) * 100)}%</div>
                <div className="max-w-md text-center text-[12px] text-muted">Acontece uma vez, depois de importar arquivos. As outras telas continuam funcionando.</div>
              </>
            )}
          </Card>
        )}
        {res?.pronto && res.vazio && <Card><Empty icon={<Scale className="h-6 w-6" />} title="Nenhuma operação no filtro">Ajuste a filial ou o período.</Empty></Card>}

        {k && (
          <>
            {!k.tem_efd && (
              <div className="flex items-start gap-2 rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-[12.5px]">
                <Info className="mt-0.5 h-4 w-4 shrink-0 text-warn" />
                <span>Nenhuma EFD-Contribuições (com Bloco M) das empresas selecionadas no período: o “hoje” mostra só o IPI. PIS/Cofins pelos documentos
                  (débitos nas saídas − créditos nas entradas): {fmtBRL(k.atual_pis_cofins_docs)}.</span>
              </div>
            )}
            {!kpiCollapsed && (
              <div className="grid shrink-0 grid-cols-2 gap-2 md:grid-cols-3 min-[1850px]:grid-cols-6">
                <Kpi label={`Hoje · PIS/Cofins + IPI${sufixo}`} icon={<Landmark className="h-3.5 w-3.5" />} value={fmtBRL(sc(k.atual_total))}
                  hint={`PIS/Cofins ${fmtMoney(sc(k.atual_pis_cofins))} · IPI ${fmtMoney(sc(k.atual_ipi))}`} />
                <Kpi label={`CBS ${pctFmt.format(p.aliq_cbs)}%${sufixo}`} icon={<Percent className="h-3.5 w-3.5" />} value={fmtBRL(sc(k.cbs_recolher))}
                  hint={`débito ${fmtMoney(sc(k.cbs_debito))} − crédito ${fmtMoney(sc(k.cbs_credito))}`} />
                <Kpi label={`IBS ${pctFmt.format(p.aliq_ibs)}%${sufixo}`} icon={<Percent className="h-3.5 w-3.5" />} value={fmtBRL(sc(k.ibs_recolher))}
                  hint={`débito ${fmtMoney(sc(k.ibs_debito))} − crédito ${fmtMoney(sc(k.ibs_credito))}`} />
                <Kpi label={`Simulado · CBS + IBS${p.ipi === 'mantido' ? ' + IPI' : ''}${sufixo}`} icon={<Wallet className="h-3.5 w-3.5" />} value={fmtBRL(sc(k.sim_total))}
                  hint={p.ipi === 'mantido' ? `IPI mantido ${fmtMoney(sc(k.sim_ipi))}` : 'IPI zerado na simulação'} />
                <Kpi label={`Variação${sufixo}`} icon={k.variacao > 0 ? <TrendingUp className="h-3.5 w-3.5" /> : <TrendingDown className="h-3.5 w-3.5" />}
                  tone={k.variacao > 0 ? 'text-bad' : 'text-ok'}
                  value={<span className={k.variacao > 0 ? 'text-bad' : 'text-ok'}>{k.variacao > 0 ? '+' : ''}{fmtBRL(sc(k.variacao))}</span>}
                  hint={k.atual_total ? `${k.variacao > 0 ? '+' : ''}${pctFmt.format((k.variacao / k.atual_total) * 100)}% sobre o que se paga hoje` : 'sem valor de hoje para comparar'} />
                <Tip content="Tributos a recolher ÷ valor contábil das saídas do período">
                  <div><Kpi label="Carga sobre as saídas" icon={<Scale className="h-3.5 w-3.5" />} value={`${pctFmt.format(k.carga_atual)}% → ${pctFmt.format(k.carga_simulada)}%`}
                    hint={`saldo credor CBS ao final: ${fmtMoney(k.cbs_saldo_credor_final)}`} /></div>
                </Tip>
              </div>
            )}
            <div className="flex flex-wrap items-center gap-2">
              <Segmented value={rs.tab as any} onChange={(tab) => upd({ tab })} options={TABS} />
              {Object.keys(rs.cfops).length > 0 && <Badge tone="warn">{Object.keys(rs.cfops).length} CFOP(s) com escolha manual</Badge>}
            </div>
            <div className="flex min-h-[420px] flex-1 flex-col">
              {rs.tab === 'mensal' && <Mensal res={res!} />}
              {rs.tab === 'cfop' && <Cfops res={res!} escolhas={rs.cfops} onChange={(c) => upd({ cfops: c })} />}
              {rs.tab === 'filial' && <GridCard title="Simulação por filial (a apuração é da empresa: o saldo credor de uma filial abate o débito de outra)"
                grid={gridOf(res!.filiais, res!.labels!, rowsOf(res!.filiais))} totals className="min-h-[300px] flex-1" />}
              {rs.tab === 'ncm' && <Ncm body={dbody} labels={res!.labels!} />}
              {rs.tab === 'premissas' && <Premissas p={p} />}
            </div>
          </>
        )}
        {!res && <div className="skeleton h-full min-h-[300px] rounded-xl" />}
      </div>
    </div>
  )
}

// ------------------------------------------------------------------------------------------------------------
function NumField({ label, value, onChange, hint }: { label: string; value: number; onChange: (v: number) => void; hint?: string }) {
  const [txt, setTxt] = useState(pctFmt.format(value))
  useEffect(() => { setTxt(pctFmt.format(value)) }, [value])
  const commit = () => {
    const v = Number(txt.replace(/\./g, '').replace(',', '.'))
    if (Number.isFinite(v) && v >= 0 && v <= 100) onChange(Math.round(v * 10000) / 10000)
    else setTxt(pctFmt.format(value))
  }
  return (
    <label className="flex flex-col gap-1">
      <span className="text-[12px] font-medium text-muted">{label}</span>
      <div className="flex h-[34px] items-center rounded-lg border bg-panel pr-2.5 focus-within:ring-2 focus-within:ring-accent/30">
        <input className="num h-full w-full rounded-lg bg-transparent px-3 text-right text-[14px] font-semibold outline-none" value={txt}
          onChange={(e) => setTxt(e.target.value)} onBlur={commit} onKeyDown={(e) => { if (e.key === 'Enter') commit() }} inputMode="decimal" />
        <span className="text-[13px] text-muted">%</span>
      </div>
      {hint && <span className="text-[11.5px] text-muted">{hint}</span>}
    </label>
  )
}

function Params({ p, setParam, onReset }: { p: ReformaParams; setParam: (x: Partial<ReformaParams>) => void; onReset: () => void }) {
  return (
    <Card className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-2 border-b px-4 py-2.5">
        <SlidersHorizontal className="h-4 w-4 text-muted" /><span className="text-[13px] font-semibold">Parâmetros da simulação</span>
        <div className="flex-1" />
        <Tip content="Voltar alíquotas, base e CFOPs ao padrão"><Button size="icon-sm" variant="ghost" onClick={onReset}><RotateCcw className="h-4 w-4" /></Button></Tip>
      </div>
      <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-auto px-4 py-3">
        <NumField label="Alíquota da CBS" value={p.aliq_cbs} onChange={(v) => setParam({ aliq_cbs: v })} hint="padrão 10,5% (informado por você para o próximo ano)" />
        <NumField label="Alíquota do IBS" value={p.aliq_ibs} onChange={(v) => setParam({ aliq_ibs: v })} hint="padrão 0,1% (alíquota de teste); use 0 para ignorar" />
        <div className="flex flex-col gap-1.5">
          <span className="text-[12px] font-medium text-muted">IPI na simulação</span>
          <Segmented value={p.ipi} onChange={(v) => setParam({ ipi: v })} options={[{ value: 'zerado', label: 'Zerado' }, { value: 'mantido', label: 'Mantido' }]} />
        </div>
        <div className="flex flex-col gap-2">
          <span className="text-[12px] font-medium text-muted">Retirar da base de cálculo</span>
          <Switch checked={p.excluir_icms} onChange={(v) => setParam({ excluir_icms: v })} label="ICMS" />
          <Switch checked={p.excluir_icms_st} onChange={(v) => setParam({ excluir_icms_st: v })} label="ICMS-ST" />
          <Switch checked={p.excluir_ipi} onChange={(v) => setParam({ excluir_ipi: v })} label="IPI" />
          <Switch checked={p.excluir_pis_cofins} onChange={(v) => setParam({ excluir_pis_cofins: v })} label="PIS e Cofins" />
          <span className="text-[11.5px] text-muted">Base = valor contábil da linha menos os tributos marcados. Vale para saídas (débito) e entradas (crédito).</span>
        </div>
        <div className="rounded-lg border bg-sunken/60 px-3 py-2 text-[11.5px] text-muted">
          Quais operações entram (vendas, compras, devoluções, transferências…) se escolhe na aba <b>Operações por CFOP</b>.
        </div>
      </div>
    </Card>
  )
}

const LINES: { key: string; label: string; strong?: boolean; sign?: string; tone?: string; group?: string; stock?: 'first' | 'last' }[] = [
  { key: 'atual_pis_cofins', label: 'PIS/Cofins a recolher (M200/M600)', group: 'Hoje (escriturado)' },
  { key: 'atual_ipi', label: 'IPI a recolher (E520)', sign: '+' },
  { key: 'atual_total', label: 'Total hoje', strong: true, sign: '=' },
  { key: 'faturamento', label: 'Saídas — valor contábil', group: 'Simulado' },
  { key: 'base_debito', label: 'Base do débito (saídas − devoluções de venda)' },
  { key: 'cbs_debito', label: 'CBS sobre as saídas', tone: 'text-bad' },
  { key: 'base_credito', label: 'Base do crédito (entradas − devoluções de compra)' },
  { key: 'cbs_credito', label: 'CBS sobre as entradas (crédito)', sign: '−', tone: 'text-ok' },
  { key: 'cbs_saldo_anterior', label: 'Saldo credor de CBS do mês anterior', sign: '−', stock: 'first' },
  { key: 'cbs_recolher', label: 'CBS a recolher', strong: true, sign: '=' },
  { key: 'cbs_saldo_credor', label: 'Saldo credor de CBS a transportar', stock: 'last' },
  { key: 'ibs_debito', label: 'IBS sobre as saídas', tone: 'text-bad' },
  { key: 'ibs_credito', label: 'IBS sobre as entradas (crédito)', sign: '−', tone: 'text-ok' },
  { key: 'ibs_recolher', label: 'IBS a recolher', strong: true, sign: '=' },
  { key: 'sim_ipi', label: 'IPI', sign: '+' },
  { key: 'sim_total', label: 'Total simulado', strong: true, sign: '=' },
  { key: 'variacao', label: 'VARIAÇÃO (simulado − hoje)', strong: true },
]

function Mensal({ res }: { res: Result }) {
  const rows = rowsOf(res.mensal)
  const mx = useMaximize()
  const total = (k: string, stock?: 'first' | 'last') => stock === 'first' ? Number(rows[0]?.[k]) || 0 : stock === 'last' ? Number(rows[rows.length - 1]?.[k]) || 0
    : rows.reduce((a, r) => a + (Number(r[k]) || 0), 0)
  const max = Math.max(1, ...rows.map((r) => Math.max(Number(r.atual_total) || 0, Number(r.sim_total) || 0)))
  return (
    <>
      <MaxBackdrop on={mx.on} onClose={mx.toggle} />
      <Card className={cx('flex min-h-0 flex-1 flex-col', mx.cls)}>
        <div className="flex flex-wrap items-center gap-3 border-b px-4 py-2">
          <span className="text-[13px] font-semibold">O que se paga hoje × o que se pagaria com CBS/IBS</span>
          <span className="flex items-center gap-3 text-[11.5px] text-muted">
            <span className="flex items-center gap-1"><i className="h-2 w-2 rounded-sm bg-muted/50" />Hoje</span>
            <span className="flex items-center gap-1"><i className="h-2 w-2 rounded-sm bg-accent/70" />Simulado</span>
          </span>
          <div className="flex-1" /><MaxButton on={mx.on} onClick={mx.toggle} size="icon-sm" />
        </div>
        <div className="flex h-[96px] shrink-0 items-end gap-3 overflow-x-auto px-4 pt-3">
          {rows.map((r) => (
            <Tip key={r.competencia} content={<span>{fmtComp(r.competencia)} · hoje {fmtBRL(r.atual_total)} · simulado {fmtBRL(r.sim_total)} · variação {fmtBRL(r.variacao)}</span>}>
              <div className="flex h-full min-w-[36px] max-w-[80px] flex-1 items-end gap-[2px]">
                <div className="flex-1 rounded-t bg-muted/50" style={{ height: `${Math.max(2, (r.atual_total / max) * 100)}%` }} />
                <div className="flex-1 rounded-t bg-accent/70" style={{ height: `${Math.max(2, (r.sim_total / max) * 100)}%` }} />
              </div>
            </Tip>
          ))}
        </div>
        <div className="min-h-0 flex-1 overflow-auto p-2">
          <table className="w-full border-collapse text-[12.5px]">
            <thead className="sticky top-0 z-[2] bg-sunken/95 backdrop-blur">
              <tr>
                <th className="sticky left-0 z-[3] min-w-[330px] bg-sunken px-3 py-2 text-left text-[11px] font-semibold uppercase tracking-wide text-muted">Linha</th>
                {rows.map((r) => <th key={r.competencia} className="px-3 py-2 text-right text-[11px] font-semibold uppercase tracking-wide text-muted">{fmtComp(r.competencia)}</th>)}
                {rows.length > 1 && <th className="px-3 py-2 text-right text-[11px] font-semibold uppercase tracking-wide text-fg">Período</th>}
              </tr>
            </thead>
            <tbody>
              {LINES.map((d) => (
                <Fragment key={d.key}>
                  {d.group && <tr className="bg-panel"><td colSpan={rows.length + 2} className="sticky left-0 px-3 pb-1 pt-3 text-[11px] font-semibold uppercase tracking-wide text-accent">{d.group}</td></tr>}
                  <tr className={cx('border-b border-line/60', d.strong && 'bg-sunken/50 font-semibold', d.key === 'variacao' && 'bg-accent/10')}>
                    <td className="sticky left-0 z-[1] bg-inherit px-3 py-1.5"><span className="inline-block w-4 text-muted">{d.sign}</span><span className={d.tone}>{d.label}</span></td>
                    {rows.map((r) => <td key={r.competencia} className={cx('num whitespace-nowrap px-3 py-1.5 text-right', d.key === 'variacao' && (r.variacao > 0 ? 'text-bad' : 'text-ok'))}>
                      {d.key === 'variacao' && r.variacao > 0 ? '+' : ''}{fmtMoney(r[d.key])}</td>)}
                    {rows.length > 1 && <td className={cx('num whitespace-nowrap px-3 py-1.5 text-right font-semibold', d.key === 'variacao' && (total('variacao') > 0 ? 'text-bad' : 'text-ok'))}>
                      {d.key === 'variacao' && total('variacao') > 0 ? '+' : ''}{fmtMoney(total(d.key, d.stock))}</td>}
                  </tr>
                </Fragment>
              ))}
            </tbody>
          </table>
          <p className="px-3 pt-3 text-[12px] text-muted">A CBS e o IBS são apurados por empresa (raiz do CNPJ), mês a mês: o crédito que passar do débito vira saldo credor e abate o mês seguinte.
            “Hoje” é o que está escriturado: PIS/Cofins a recolher do Bloco M e IPI a recolher do Bloco E.</p>
        </div>
      </Card>
    </>
  )
}

function Cfops({ res, escolhas, onChange }: { res: Result; escolhas: Record<string, boolean>; onChange: (c: Record<string, boolean>) => void }) {
  const [lado, setLado] = useState<'' | 'saida' | 'entrada'>('')
  const g = useMemo(() => {
    let rows = rowsOf(res.cfops)
    if (lado) rows = rows.filter((r) => r.lado === lado)
    rows = rows.map((r) => ({ ...r, lado_txt: r.lado === 'saida' ? 'Saída' : 'Entrada', papel_txt: r.papel === 'devolucao' ? 'Devolução (reduz o outro lado)' : '' }))
    const sec = res.cfops!
    const cols = ['incluir', 'lado_txt', 'cfop', 'grupo', 'papel_txt', 'linhas', 'vl_contabil', 'base', 'efeito_cbs', 'vl_icms', 'vl_icms_st', 'vl_ipi', 'vl_pis', 'vl_cofins']
    const t: Table = { columns: cols, types: cols.map((c) => (sec.columns.includes(c) ? sec.types[sec.columns.indexOf(c)] : 'text')), rows: [] }
    const toggle = (r: GridRow) => {
      const kk = r.cells.chave as string
      const next = { ...escolhas }
      const v = !r.cells.incluir
      if (v === r.cells.padrao) delete next[kk]
      else next[kk] = v
      onChange(next)
    }
    return gridOf(t, { ...res.labels, lado_txt: 'Lado', papel_txt: 'Papel', incluir: 'Entra' }, rows, {
      widths: { incluir: 70, grupo: 300, papel_txt: 210 },
      render: {
        incluir: (r) => <div className="flex items-center gap-1.5" onClick={(e) => { e.stopPropagation(); toggle(r) }}>
          <Checkbox checked={!!r.cells.incluir} />{r.cells.incluir !== r.cells.padrao && <span className="h-1.5 w-1.5 rounded-full bg-warn" title="alterado manualmente" />}</div>,
        efeito_cbs: (r) => { const v = Number(r.cells.efeito_cbs) || 0; return <span className={cx('num', v > 0 ? 'text-bad' : v < 0 ? 'text-ok' : 'text-muted')}>{fmtMoney(v)}</span> },
      },
    })
  }, [res, lado, escolhas, onChange])
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex items-start gap-2 rounded-lg border bg-panel px-3 py-2 text-[12.5px] text-muted">
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-info" />
        <span>Marque o que entra na simulação. Padrão: entram compras e vendas (inclusive com ST), energia, comunicação, transporte, ativo imobilizado, uso e consumo,
          serviços com ISS, importações e os créditos que só existem na EFD-Contribuições (sem CFOP); devoluções entram abatendo o outro lado.
          Ficam fora: transferências entre estabelecimentos, exportações, remessas/retornos (x9xx) e créditos de ICMS (x6xx). São premissas — ajuste ao seu caso.
          “Efeito na CBS” positivo aumenta o débito; negativo é crédito.</span>
      </div>
      <GridCard title="Operações por CFOP" grid={g} totals className="min-h-[300px] flex-1"
        actions={<div className="flex items-center gap-2">
          <Segmented value={lado} onChange={setLado} options={[{ value: '', label: 'Todas' }, { value: 'saida', label: 'Saídas' }, { value: 'entrada', label: 'Entradas' }]} />
          {Object.keys(escolhas).length > 0 && <Button size="sm" variant="ghost" icon={<RotateCcw className="h-3.5 w-3.5" />} onClick={() => onChange({})}>Padrão</Button>}
        </div>} />
    </div>
  )
}

function Ncm({ body, labels }: { body: any; labels: Record<string, string> }) {
  const [t, setT] = useState<Table | null>(null)
  const [loading, setLoading] = useState(false)
  const key = JSON.stringify(body)
  useEffect(() => {
    let alive = true
    setLoading(true)
    api.post<Table>('/api/reforma/ncm', body).then((r) => alive && setT(r)).catch((e) => toast.error(e.message)).finally(() => alive && setLoading(false))
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  const g = useMemo(() => gridOf(t ?? undefined, labels, rowsOf(t ?? undefined), {
    widths: { descr_exemplo: 260 },
    render: { cbs_liquida: (r) => { const v = Number(r.cells.cbs_liquida) || 0; return <span className={cx('num font-semibold', v > 0 ? 'text-bad' : 'text-ok')}>{fmtMoney(v)}</span> } },
  }), [t, labels])
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex items-start gap-2 rounded-lg border bg-panel px-3 py-2 text-[12.5px] text-muted">
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-info" />
        <span>CBS por NCM com os mesmos parâmetros e CFOPs: débito nas vendas e crédito nas compras do mesmo NCM. Os 500 NCMs de maior efeito.
          Linhas sem item (NFC-e/notas sem C170, frete, energia, serviços) aparecem como “(sem NCM)”.</span>
      </div>
      <GridCard title={<span className="flex items-center gap-2">CBS por NCM {loading && <Spinner />}</span>} grid={g} totals className="min-h-[300px] flex-1" />
    </div>
  )
}

function Premissas({ p }: { p: ReformaParams }) {
  const base = ['valor contábil', p.excluir_icms && 'ICMS', p.excluir_icms_st && 'ICMS-ST', p.excluir_ipi && 'IPI', p.excluir_pis_cofins && 'PIS/Cofins'].filter(Boolean).join(' − ')
  return (
    <Card className="flex-1 overflow-auto px-5 py-4 text-[13px] leading-relaxed">
      <h3 className="mb-2 text-[14px] font-semibold">Como a simulação é calculada</h3>
      <ul className="ml-5 list-disc space-y-1.5">
        <li>As operações do período selecionado são recalculadas como se valesse a regra nova: CBS de <b>{pctFmt.format(p.aliq_cbs)}%</b> e IBS de <b>{pctFmt.format(p.aliq_ibs)}%</b>.</li>
        <li>Base de cálculo de cada linha: <b>{base}</b>. A mesma regra vale para o débito (saídas) e para o crédito (entradas).</li>
        <li>Saídas: base de saídas do SPED Fiscal (C100/C170/C190, C500, D100, D500, D700). Entradas: base consolidada SPED Fiscal + EFD-Contribuições, incluindo serviços e créditos que só estão na EFD-Contribuições.</li>
        <li>Crédito amplo: toda entrada marcada na aba CFOP gera crédito (inclusive uso e consumo e energia), sem as restrições de hoje.</li>
        <li>Apuração por empresa (raiz do CNPJ), mês a mês; crédito maior que o débito vira saldo credor e abate o mês seguinte.</li>
        <li>IPI: {p.ipi === 'zerado' ? 'zerado na simulação.' : 'mantido como apurado hoje (E520).'}</li>
        <li>Comparação com hoje: PIS/Cofins a recolher do M200/M600 (EFD-Contribuições) e IPI a recolher do E520 (SPED Fiscal). ICMS fica igual nos dois lados e não entra na comparação.</li>
        <li>“Média mensal” e “Projeção 12 meses” só reescalam os indicadores pelo número de meses selecionados.</li>
      </ul>
      <h3 className="mb-2 mt-5 text-[14px] font-semibold">O que não está na conta</h3>
      <ul className="ml-5 list-disc space-y-1.5">
        <li>Alíquotas reduzidas, regimes específicos e diferenciados, crédito presumido, imunidades e isenções por produto — a alíquota é única para tudo o que estiver marcado.</li>
        <li>Fornecedores do Simples Nacional (o crédito deles pode ser menor) e aquisições de pessoa física.</li>
        <li>Mudança de preços por causa da reforma, split payment e prazos de ressarcimento do saldo credor.</li>
        <li>Serviços prestados que não estejam no SPED Fiscal (ex.: só na EFD-Contribuições ou em notas municipais).</li>
        <li>Imposto Seletivo.</li>
      </ul>
      <p className="mt-5 text-[12px] text-muted">As alíquotas e as premissas são parâmetros desta tela e não substituem a leitura da legislação. Confira cada premissa antes de usar o número.</p>
    </Card>
  )
}

