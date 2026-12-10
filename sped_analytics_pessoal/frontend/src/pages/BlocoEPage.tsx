import { AlertTriangle, ArrowDownCircle, ArrowUpCircle, Building2, CalendarRange, CheckCircle2, FileSpreadsheet, Info, Landmark, PiggyBank, Receipt, Scale, Wallet, XCircle } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { toast } from 'sonner'
import { FilterButton, MultiList } from '../components/FilterBar'
import { IndexBanner } from '../components/IndexBanner'
import { CollapseToggle, MaxBackdrop, MaxButton, useCollapsed, useDragHeight, useMaximize } from '../components/layout'
import { GridCard, gridOf, rowsOf } from '../components/SectionGrid'
import { Badge, Button, Card, Empty, Kpi, Segmented, Select, Spinner, Switch, Tip, cx } from '../components/ui'
import { api } from '../lib/api'
import { runExport } from '../lib/exporting'
import { fmtBRL, fmtCnpj, fmtComp, fmtMoney } from '../lib/format'
import { useApp } from '../lib/store'
import type { BlocoEState, Table } from '../lib/types'
import type { GridRow } from '../components/DataGrid'

interface Overview {
  arquivos: { id_arquivo: number; competencia: string; cnpj: string; nome: string; indexado: boolean; linhas_e: number }[]
  filiais: { cnpj: string; nome: string; uf: string; competencias: string[] }[]
  competencias: string[]; pendentes: number; sem_bloco_e: number
}
interface Result {
  sections: Record<string, Table>; labels: Record<string, string>; divergencias: number; conf_diferencas: number; arquivos: number; ms: number
  kpis: Record<string, number>
  leiaute: { reg: string; linhas: number; campos_encontrados: number[]; campos_esperados: number[] }[]
}

const TABS = [
  { value: 'resumo', label: 'Apuração do ICMS' }, { value: 'st', label: 'ICMS-ST' }, { value: 'difal', label: 'DIFAL/FCP' },
  { value: 'ipi', label: 'IPI' }, { value: 'ajustes', label: 'Ajustes' }, { value: 'obrigacoes', label: 'Obrigações a recolher' },
  { value: 'cfop', label: 'Documentos por CFOP' }, { value: 'conferencia', label: 'Conferência' }, { value: 'verificacoes', label: 'Verificações' },
]
const HIDE = new Set(['file_id', 'nome_filial'])

export function BlocoEPage() {
  const { state, set, dataVersion } = useApp()
  const bs = state.blocoe
  const upd = useCallback((p: Partial<BlocoEState>) => set((s) => ({ blocoe: { ...s.blocoe, ...p } })), [set])
  const [ov, setOv] = useState<Overview | null>(null)
  const [res, setRes] = useState<Result | null>(null)
  const [loading, setLoading] = useState(false)
  const loadOv = useCallback(() => api.get<Overview>('/api/blocoe/overview').then(setOv).catch((e) => toast.error(e.message)), [])
  useEffect(() => { loadOv() }, [loadOv, dataVersion])
  const body = useMemo(() => ({ filiais: bs.filiais, comp_ini: bs.comp_ini, comp_fim: bs.comp_fim }), [bs.filiais, bs.comp_ini, bs.comp_fim])
  const key = JSON.stringify(body) + dataVersion + (ov?.pendentes ?? '')
  useEffect(() => {
    let alive = true
    setLoading(true)
    api.post<Result>('/api/blocoe/query', body).then((r) => alive && setRes(r)).catch((e) => toast.error(e.message)).finally(() => alive && setLoading(false))
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  const [kpiCollapsed, setKpiCollapsed] = useCollapsed('blocoe-kpis')

  if (ov && ov.arquivos.length === 0) {
    return (
      <div className="p-5"><Card><Empty icon={<Receipt className="h-6 w-6" />} title="Nenhum SPED Fiscal importado">
        Importe os arquivos na tela <button className="font-medium text-accent underline" onClick={() => set({ page: 'arquivos' })}>Arquivos</button>.
      </Empty></Card></div>
    )
  }
  const comps = ov?.competencias ?? []
  const filOpts = (ov?.filiais ?? []).map((e) => [e.cnpj, `${e.nome} · ${e.uf} (${e.competencias.length} mês(es))`] as [string, string])
  const k = res?.kpis

  return (
    <div className="flex h-full min-h-0 flex-col gap-2 overflow-auto p-3 tall:gap-3 tall:p-5">
      <div className="flex flex-wrap items-center gap-2">
        <FilterButton icon={<Building2 className="h-4 w-4" />} label="Filial" count={bs.filiais.length}
          summary={bs.filiais.length === 1 ? (filOpts.find((e) => e[0] === bs.filiais[0])?.[1] ?? fmtCnpj(bs.filiais[0])) : bs.filiais.length ? `${bs.filiais.length} filiais` : undefined}>
          <MultiList options={filOpts} value={bs.filiais} onChange={(v) => upd({ filiais: v })} format={fmtCnpj} />
        </FilterButton>
        <div className="flex h-[34px] items-center gap-1 rounded-lg border bg-panel pl-2 pr-0.5 text-[12.5px]">
          <CalendarRange className="h-4 w-4 text-muted" />
          <Select className="border-0" value={bs.comp_ini || ''} onChange={(e) => upd({ comp_ini: e.target.value || undefined })}>
            <option value="">Início</option>{comps.map((c) => <option key={c} value={c}>{fmtComp(c)}</option>)}
          </Select>
          <span className="text-muted">a</span>
          <Select className="border-0" value={bs.comp_fim || ''} onChange={(e) => upd({ comp_fim: e.target.value || undefined })}>
            <option value="">Fim</option>{comps.map((c) => <option key={c} value={c}>{fmtComp(c)}</option>)}
          </Select>
        </div>
        <div className="flex-1" />
        {loading ? <Spinner /> : res && <span className="text-[12px] text-muted">{res.arquivos} arquivo(s) · {res.ms} ms</span>}
        <CollapseToggle collapsed={kpiCollapsed} onToggle={() => setKpiCollapsed(!kpiCollapsed)} label="indicadores" />
        <Button variant="primary" icon={<FileSpreadsheet className="h-4 w-4" />} onClick={() => runExport('/api/export/blocoe', body, 'Excel do Bloco E')}>Excel</Button>
      </div>

      <IndexBanner tipo="ICMS_IPI" onDone={loadOv} />
      {ov && ov.sem_bloco_e > 0 && <div className="flex items-center gap-2 text-[12.5px] text-muted"><Info className="h-4 w-4" />{ov.sem_bloco_e} arquivo(s) sem registros de apuração no Bloco E.</div>}
      {res && res.leiaute.length > 0 && (
        <div className="flex items-start gap-2 rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-[12.5px]">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warn" />
          <span>Leiaute diferente do esperado: {res.leiaute.map((w) => `${w.reg} (${w.linhas} linha(s) com ${w.campos_encontrados.join('/')} campos; esperado ${w.campos_esperados.join(' ou ')})`).join('; ')}.
            Os valores dessas linhas podem estar em campos deslocados — confira na tela SPED Fiscal (linha original).</span>
        </div>
      )}

      {!kpiCollapsed && (
        <div className="grid shrink-0 grid-cols-2 gap-2 md:grid-cols-3 min-[1500px]:grid-cols-6">
          <Kpi label="Débitos de ICMS" icon={<ArrowUpCircle className="h-3.5 w-3.5" />} tone="text-bad" loading={!res} value={fmtBRL(k?.debitos)}
            hint={k ? `documentos ${fmtMoney(k.debitos_documentos)} · ajustes ${fmtMoney(k.debitos - k.debitos_documentos)}` : undefined} />
          <Kpi label="Créditos de ICMS" icon={<ArrowDownCircle className="h-3.5 w-3.5" />} tone="text-ok" loading={!res} value={fmtBRL(k?.creditos)}
            hint={k ? `documentos ${fmtMoney(k.creditos_documentos)} · ajustes ${fmtMoney(k.creditos - k.creditos_documentos)}` : undefined} />
          <Kpi label="ICMS a recolher" icon={<Receipt className="h-3.5 w-3.5" />} tone="text-bad" loading={!res} value={fmtBRL(k ? k.icms_recolher + k.deb_esp : null)}
            hint={k ? `apurado ${fmtMoney(k.icms_recolher)} · deduções ${fmtMoney(k.deducoes)} · déb. especiais ${fmtMoney(k.deb_esp)}` : undefined} />
          <Tip content="Último período selecionado de cada filial (saldos credores são estoque: não se somam mês a mês)">
            <div><Kpi label="Saldo credor de ICMS" icon={<PiggyBank className="h-3.5 w-3.5" />} tone="text-ok" loading={!res} value={fmtBRL(k?.sld_credor_final)} hint={k ? `no início do período ${fmtMoney(k.sld_credor_inicial)} · a usar nos próximos meses` : undefined} /></div>
          </Tip>
          <Kpi label="ST · DIFAL/FCP · IPI" icon={<Landmark className="h-3.5 w-3.5" />} loading={!res}
            value={fmtBRL(k ? k.st_recolher + k.st_deb_esp + k.difal_recolher + k.fcp_recolher + k.difal_deb_esp + k.ipi_recolher : null)}
            hint={k ? `ST ${fmtMoney(k.st_recolher + k.st_deb_esp)} · DIFAL/FCP ${fmtMoney(k.difal_recolher + k.fcp_recolher + k.difal_deb_esp)} · IPI ${fmtMoney(k.ipi_recolher)}` : undefined} />
          <Kpi label="Total a pagar" icon={<Wallet className="h-3.5 w-3.5" />} tone="text-bad" loading={!res} value={fmtBRL(k?.total_pagar)}
            hint={k ? `saldos credores (ICMS, ST, DIFAL, IPI): ${fmtMoney(k.total_credor)}` : undefined} />
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <Segmented value={bs.tab as any} onChange={(tab) => upd({ tab })} options={TABS.map((t) => ({
          ...t, label: t.value === 'verificacoes' && res?.divergencias ? `${t.label} (${res.divergencias})`
            : t.value === 'conferencia' && res?.conf_diferencas ? `${t.label} (${res.conf_diferencas})` : t.label,
        }))} />
        {res && res.divergencias > 0 && <Badge tone="bad"><XCircle className="h-3 w-3" />{res.divergencias} divergência(s) nas verificações</Badge>}
        {res && res.divergencias === 0 && res.arquivos > 0 && <Badge tone="ok"><CheckCircle2 className="h-3 w-3" />verificações aritméticas sem divergência</Badge>}
      </div>

      <div className="flex min-h-[420px] flex-1 flex-col">
        {!res ? <div className="skeleton h-full min-h-[300px] rounded-xl" /> : (
          <>
            {bs.tab === 'resumo' && <Demonstrativo res={res} />}
            {bs.tab === 'st' && <Stack res={res} items={[{ key: 'st', title: 'Apuração do ICMS-ST por UF (E200/E210)', empty: 'Nenhum E210 no período (sem ICMS-ST a apurar)' }]} />}
            {bs.tab === 'difal' && <Stack res={res} items={[{ key: 'difal', title: 'Apuração do DIFAL e do FCP por UF (E300/E310)', empty: 'Nenhum E310 no período' }]} />}
            {bs.tab === 'ipi' && <Stack res={res} items={[
              { key: 'ipi', title: 'Apuração do IPI (E520)', empty: 'Nenhum E520 no período (estabelecimento não contribuinte do IPI)' },
              { key: 'ipi_cfop', title: 'IPI por CFOP e CST (E510)' }, { key: 'ipi_ajustes', title: 'Ajustes da apuração do IPI (E530)', empty: 'Nenhum ajuste' }]} />}
            {bs.tab === 'ajustes' && <Ajustes res={res} />}
            {bs.tab === 'obrigacoes' && <Stack res={res} items={[
              { key: 'obrigacoes', title: 'Obrigações recolhidas ou a recolher (E116, E250, E316)', empty: 'Nenhuma obrigação informada no período' },
              { key: 'declaratorios', title: 'Valores declaratórios (E115)', empty: 'Nenhum E115 no período' }]} />}
            {bs.tab === 'cfop' && <PorCfop res={res} />}
            {bs.tab === 'conferencia' && <Conferencia res={res} />}
            {bs.tab === 'verificacoes' && <Verificacoes res={res} />}
          </>
        )}
      </div>
    </div>
  )
}

// ------------------------------------------------------------------------------------------------------------
const diffRender = (k: string) => (r: GridRow) => {
  const v = Number(r.cells[k]) || 0
  return <span className={cx('num', Math.abs(v) > 0.009 ? 'font-semibold text-bad' : 'text-ok')}>{fmtMoney(v)}</span>
}

function Stack({ res, items }: { res: Result; items: { key: string; title: string; empty?: string }[] }) {
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      {items.map((it) => {
        const g = gridOf(res.sections[it.key], res.labels, rowsOf(res.sections[it.key]), { hide: HIDE })
        return <GridCard key={it.key} title={it.title} grid={g} totals empty={it.empty} className="min-h-[220px] flex-1" />
      })}
    </div>
  )
}

function Ajustes({ res }: { res: Result }) {
  const g = useMemo(() => gridOf(res.sections.ajustes, res.labels, rowsOf(res.sections.ajustes), { hide: HIDE }), [res])
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex items-start gap-2 rounded-lg border bg-panel px-3 py-2 text-[12.5px] text-muted">
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-info" />
        <span>Ajustes da apuração (benefícios, estornos, outros débitos e créditos). A coluna “Utilização do ajuste” vem do 4º caractere do código
          (Tabela 5.1.1 da UF): 0 outros débitos, 1 estorno de créditos, 2 outros créditos, 3 estorno de débitos, 4 deduções, 5 débitos especiais.</span>
      </div>
      <GridCard title="Ajustes (E111 · E220 · E311)" grid={g} totals empty="Nenhum ajuste no período" className="min-h-[300px] flex-1" />
    </div>
  )
}

const DEMO: { key: string; label: string; strong?: boolean; sign?: string; tone?: string }[] = [
  { key: 'vl_tot_debitos', label: 'Débitos pelas saídas (documentos)' },
  { key: 'vl_aj_debitos', label: 'Ajustes de débito nos documentos', sign: '+' },
  { key: 'vl_tot_aj_debitos', label: 'Outros débitos (ajustes da apuração)', sign: '+' },
  { key: 'vl_estornos_cred', label: 'Estornos de créditos', sign: '+' },
  { key: 'total_debitos', label: 'Total de débitos', strong: true, sign: '=', tone: 'text-bad' },
  { key: 'vl_tot_creditos', label: 'Créditos pelas entradas (documentos)' },
  { key: 'vl_aj_creditos', label: 'Ajustes de crédito nos documentos', sign: '+' },
  { key: 'vl_tot_aj_creditos', label: 'Outros créditos (ajustes da apuração)', sign: '+' },
  { key: 'vl_estornos_deb', label: 'Estornos de débitos', sign: '+' },
  { key: 'total_creditos', label: 'Total de créditos do período', strong: true, sign: '=', tone: 'text-ok' },
  { key: 'vl_sld_credor_ant', label: 'Saldo credor do período anterior', sign: '+' },
  { key: 'vl_sld_apurado', label: 'Saldo devedor apurado', strong: true, sign: '=' },
  { key: 'vl_tot_ded', label: 'Deduções', sign: '−' },
  { key: 'vl_icms_recolher', label: 'ICMS A RECOLHER', strong: true, sign: '=', tone: 'text-bad' },
  { key: 'deb_esp', label: 'Débitos especiais (extra-apuração)', sign: '+' },
  { key: 'vl_sld_credor_transportar', label: 'SALDO CREDOR A TRANSPORTAR', strong: true, sign: '=', tone: 'text-ok' },
]

function Demonstrativo({ res }: { res: Result }) {
  const rows = rowsOf(res.sections.apuracao)
  const comps = [...new Set(rows.map((r) => r.competencia as string))].sort()
  const val = (c: string | null, k: string) => rows.filter((r) => c == null || r.competencia === c).reduce((a, r) => a + (Number(r[k]) || 0), 0)
  // saldos credores são estoque: no total, o saldo anterior é o do primeiro mês e o saldo a transportar é o do último
  const STOCK_FIRST = new Set(['vl_sld_credor_ant'])
  const STOCK_LAST = new Set(['vl_sld_credor_transportar'])
  const total = (k: string) => {
    if (!STOCK_FIRST.has(k) && !STOCK_LAST.has(k)) return val(null, k)
    const byFil = new Map<string, Record<string, any>[]>()
    rows.forEach((r) => byFil.set(r.cnpj_filial, [...(byFil.get(r.cnpj_filial) ?? []), r]))
    let s = 0
    byFil.forEach((l) => { const o = l.sort((a, b) => a.competencia.localeCompare(b.competencia)); s += Number((STOCK_FIRST.has(k) ? o[0] : o[o.length - 1])[k]) || 0 })
    return s
  }
  const chart = comps.map((c) => ({ c, deb: val(c, 'total_debitos'), cred: val(c, 'total_creditos'), rec: val(c, 'vl_icms_recolher') + val(c, 'deb_esp'), sld: val(c, 'vl_sld_credor_transportar') }))
  const max = Math.max(1, ...chart.map((d) => Math.max(d.deb, d.cred, d.sld)))
  const mx = useMaximize()
  const [sel, setSel] = useState<GridRow | null>(null)
  const filiais = useMemo(() => gridOf(res.sections.apuracao, res.labels, rows, { hide: HIDE }), [res]) // eslint-disable-line react-hooks/exhaustive-deps
  const { h, handle } = useDragHeight('blocoe-apur', 260)
  if (!rows.length) return <Card className="flex-1"><Empty icon={<Scale className="h-6 w-6" />} title="Nenhum E110 no período">Os arquivos selecionados não têm a apuração do ICMS no Bloco E.</Empty></Card>
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <MaxBackdrop on={mx.on} onClose={mx.toggle} />
      <Card className={cx('flex min-h-[320px] flex-1 flex-col', mx.cls)}>
        <div className="flex flex-wrap items-center gap-3 border-b px-4 py-2">
          <span className="text-[13px] font-semibold">Demonstrativo da apuração do ICMS (E110) por competência</span>
          <span className="flex items-center gap-3 text-[11.5px] text-muted">
            <span className="flex items-center gap-1"><i className="h-2 w-2 rounded-sm bg-bad/60" />Débitos</span>
            <span className="flex items-center gap-1"><i className="h-2 w-2 rounded-sm bg-ok/70" />Créditos</span>
            <span className="flex items-center gap-1"><i className="h-2 w-2 rounded-sm bg-accent/60" />A recolher</span>
            <span className="flex items-center gap-1"><i className="h-2 w-2 rounded-sm bg-ok/30" />Saldo credor</span>
          </span>
          <div className="flex-1" /><MaxButton on={mx.on} onClick={mx.toggle} size="icon-sm" />
        </div>
        <div className="flex h-[96px] shrink-0 items-end gap-3 overflow-x-auto px-4 pt-3">
          {chart.map((d) => (
            <Tip key={d.c} content={<span>{fmtComp(d.c)} · débitos {fmtBRL(d.deb)} · créditos {fmtBRL(d.cred)} · a recolher {fmtBRL(d.rec)} · saldo credor {fmtBRL(d.sld)}</span>}>
              <div className="flex h-full min-w-[48px] max-w-[100px] flex-1 items-end gap-[2px]">
                <div className="flex-1 rounded-t bg-bad/60" style={{ height: `${Math.max(2, (d.deb / max) * 100)}%` }} />
                <div className="flex-1 rounded-t bg-ok/70" style={{ height: `${Math.max(2, (d.cred / max) * 100)}%` }} />
                <div className="flex-1 rounded-t bg-accent/60" style={{ height: `${Math.max(2, (d.rec / max) * 100)}%` }} />
                <div className="flex-1 rounded-t bg-ok/30" style={{ height: `${Math.max(2, (d.sld / max) * 100)}%` }} />
              </div>
            </Tip>
          ))}
        </div>
        <div className="min-h-0 flex-1 overflow-auto p-2">
          <table className="w-full border-collapse text-[12.5px]">
            <thead className="sticky top-0 z-[2] bg-sunken/95 backdrop-blur">
              <tr>
                <th className="sticky left-0 z-[3] min-w-[320px] bg-sunken px-3 py-2 text-left text-[11px] font-semibold uppercase tracking-wide text-muted">Linha do demonstrativo</th>
                {comps.map((c) => <th key={c} className="px-3 py-2 text-right text-[11px] font-semibold uppercase tracking-wide text-muted">{fmtComp(c)}</th>)}
                {comps.length > 1 && <th className="px-3 py-2 text-right text-[11px] font-semibold uppercase tracking-wide text-fg">Período</th>}
              </tr>
            </thead>
            <tbody>
              {DEMO.map((d) => (
                <tr key={d.key} className={cx('border-b border-line/60', d.strong && 'bg-sunken/50 font-semibold', (d.key === 'vl_icms_recolher' || d.key === 'vl_sld_credor_transportar') && 'bg-accent/10')}>
                  <td className="sticky left-0 z-[1] bg-inherit px-3 py-1.5"><span className="inline-block w-4 text-muted">{d.sign}</span><span className={d.tone}>{d.label}</span>
                    {!d.key.startsWith('total') && <span className="ml-1.5 font-mono text-[10.5px] font-normal text-muted">{d.key.toUpperCase()}</span>}</td>
                  {comps.map((c) => <td key={c} className="num whitespace-nowrap px-3 py-1.5 text-right">{fmtMoney(val(c, d.key))}</td>)}
                  {comps.length > 1 && <td className="num whitespace-nowrap px-3 py-1.5 text-right font-semibold">{fmtMoney(total(d.key))}</td>}
                </tr>
              ))}
            </tbody>
          </table>
          <p className="px-3 pt-3 text-[12px] text-muted">Valores do E110 somados entre as filiais selecionadas. Na coluna “Período”, o saldo credor anterior é o do primeiro mês
            e o saldo credor a transportar é o do último mês de cada filial. O crédito que você pode usar é o total de créditos do mês mais o saldo credor anterior;
            o que passar dos débitos vira saldo credor para o mês seguinte.</p>
        </div>
      </Card>
      {handle}
      <div className="flex shrink-0 flex-col" style={{ height: h }}>
        <GridCard title="Por filial e competência (E110)" grid={filiais} totals selectedId={sel?.id} onSelect={(r) => setSel((s) => (s?.id === r.id ? null : r))} className="flex-1" />
      </div>
    </div>
  )
}

function PorCfop({ res }: { res: Result }) {
  const [tipo, setTipo] = useState<'' | 'Entrada' | 'Saída'>('')
  const [semCredito, setSemCredito] = useState(false)
  const [agrupar, setAgrupar] = useState(true)
  const g = useMemo(() => {
    let rows = rowsOf(res.sections.cfop)
    if (tipo) rows = rows.filter((r) => r.tipo === tipo)
    if (semCredito) rows = rows.filter((r) => r.tipo === 'Entrada' && Math.abs(Number(r.vl_icms) || 0) < 0.005 && Number(r.vl_opr) > 0)
    if (agrupar) {
      const m = new Map<string, Record<string, any>>()
      rows.forEach((r) => {
        const kk = `${r.tipo}|${r.cfop}|${r.cst_icms}|${r.aliq_icms}`
        const o = m.get(kk) ?? { tipo: r.tipo, lado: r.lado, cfop: r.cfop, cst_icms: r.cst_icms, aliq_icms: r.aliq_icms, registros: 0, vl_opr: 0, vl_bc_icms: 0, vl_icms: 0, vl_icms_st: 0, vl_ipi: 0, chave: kk }
        ;['registros', 'vl_opr', 'vl_bc_icms', 'vl_icms', 'vl_icms_st', 'vl_ipi'].forEach((c) => { o[c] += Number(r[c]) || 0 })
        m.set(kk, o)
      })
      rows = [...m.values()].sort((a, b) => b.vl_opr - a.vl_opr)
      const sec = res.sections.cfop
      const t = { ...sec, columns: ['tipo', 'lado', 'cfop', 'cst_icms', 'aliq_icms', 'registros', 'vl_opr', 'vl_bc_icms', 'vl_icms', 'vl_icms_st', 'vl_ipi'] }
      t.types = t.columns.map((c) => sec.types[sec.columns.indexOf(c)])
      return gridOf(t, res.labels, rows)
    }
    return gridOf(res.sections.cfop, res.labels, rows, { hide: HIDE })
  }, [res, tipo, semCredito, agrupar])
  const k = res.kpis
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex items-start gap-2 rounded-lg border bg-panel px-3 py-2 text-[12.5px] text-muted">
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-info" />
        <span>Soma dos registros analíticos dos documentos (C190, C590, D190, D590, D730) — a origem dos débitos e créditos do E110.
          “Só entradas sem crédito” lista as entradas com valor e ICMS zero: {fmtBRL(k.entradas_sem_credito_valor)} em {k.entradas_sem_credito_cfops} CFOP(s).
          Revise se há crédito a recuperar (ex.: ativo imobilizado via CIAP, energia, insumos) — o direito depende da legislação da UF e do uso da mercadoria.</span>
      </div>
      <GridCard title="Documentos por CFOP" grid={g} totals className="min-h-[300px] flex-1"
        actions={<div className="flex flex-wrap items-center gap-3">
          <Segmented value={tipo} onChange={setTipo} options={[{ value: '', label: 'Todos' }, { value: 'Entrada', label: 'Entradas' }, { value: 'Saída', label: 'Saídas' }]} />
          <Switch checked={semCredito} onChange={setSemCredito} label="Só entradas sem crédito" />
          <Switch checked={agrupar} onChange={setAgrupar} label="Somar meses e filiais" />
        </div>} />
    </div>
  )
}

function Conferencia({ res }: { res: Result }) {
  const [onlyDiff, setOnlyDiff] = useState(false)
  const g = useMemo(() => {
    let rows = rowsOf(res.sections.conferencia)
    if (onlyDiff) rows = rows.filter((r) => Math.abs(Number(r.diferenca) || 0) > 0.009)
    return gridOf(res.sections.conferencia, res.labels, rows, { hide: HIDE, render: { diferenca: diffRender('diferenca') } })
  }, [res, onlyDiff])
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex items-start gap-2 rounded-lg border bg-panel px-3 py-2 text-[12.5px] text-muted">
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-info" />
        <span>Débitos e créditos “pelos documentos” do E110 comparados com a soma do ICMS dos analíticos C190, C590, D190, D590 e D730 do mesmo arquivo
          (CFOP 5, 6, 7 e 1605 = débito; 1, 2, 3 e 5605 = crédito). Outros registros que também compõem esses campos (cupom fiscal C400/C490, CF-e SAT
          C800/C850, D300/D350, D400, D600/D690 etc.) não entram e podem explicar diferenças. IPI: E520 comparado com o E510.</span>
      </div>
      <GridCard title="Conferência da apuração com os documentos" grid={g} totals className="min-h-[300px] flex-1"
        actions={<Switch checked={onlyDiff} onChange={setOnlyDiff} label="Só diferenças" />} />
    </div>
  )
}

function Verificacoes({ res }: { res: Result }) {
  const [onlyDiv, setOnlyDiv] = useState(false)
  const g = useMemo(() => {
    let rows = rowsOf(res.sections.verificacoes)
    if (onlyDiv) rows = rows.filter((r) => r.status !== 'OK')
    return gridOf(res.sections.verificacoes, res.labels, rows, {
      hide: HIDE, widths: { verificacao: 520, status: 110 },
      render: {
        status: (r) => r.cells.status === 'OK' ? <Badge tone="ok"><CheckCircle2 className="h-3 w-3" />OK</Badge> : <Badge tone="bad"><XCircle className="h-3 w-3" />Divergente</Badge>,
        diferenca: diffRender('diferenca'),
      },
    })
  }, [res, onlyDiv])
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex items-start gap-2 rounded-lg border bg-panel px-3 py-2 text-[12.5px] text-muted">
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-info" />
        <span>Conferências aritméticas entre os registros do Bloco E (saldo apurado, ICMS a recolher, saldo credor, ajustes do E111, obrigações do E116/E250,
          saldo credor anterior = saldo transportado no mês anterior, ST, DIFAL/FCP e IPI). Tolerância de R$ 0,01.</span>
      </div>
      <GridCard title="Verificações" grid={g} className="min-h-[300px] flex-1" actions={<Switch checked={onlyDiv} onChange={setOnlyDiv} label="Só divergências" />} />
    </div>
  )
}

