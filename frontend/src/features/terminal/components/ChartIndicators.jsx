import { useState } from 'react';
import PropTypes from 'prop-types';
import { Eye, EyeOff, Plus, Settings2, X } from 'lucide-react';
import { Button } from '@/shared/components/ui/button';
import { Input } from '@/shared/components/ui/input';
import { Popover, PopoverContent, PopoverTrigger } from '@/shared/components/ui/popover';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/shared/components/ui/select';
import { formatNumber } from '@/shared/utils/formatters';
import { createIndicator, INDICATORS, INDICATOR_BY_TYPE, INDICATOR_SOURCES, indicatorLabel, MAX_INDICATOR_PERIOD } from '../charts/chartModel';

export function IndicatorLibrary({ indicators, onChange, intraday }) {
  const [query, setQuery] = useState('');
  const matches = INDICATORS.filter(({ label, search }) => `${label} ${search ?? ''}`.toLowerCase().includes(query.trim().toLowerCase()));
  return <div className="w-60 max-w-[calc(100vw-2rem)] space-y-1.5">
    <Input type="search" value={query} onChange={(event) => setQuery(event.target.value)}
      aria-label="Search indicators" placeholder="Find an indicator" className="h-8 text-xs" />
    {matches.map(({ type, label, multiple, intraday: intradayOnly, color }) => {
      const installed = indicators.filter((study) => study.type === type);
      const single = multiple ? null : installed[0];
      const action = single ? single.visible ? 'Added' : 'Show' : 'Add';
      const unavailable = intradayOnly && !intraday;
      return <Button key={type} type="button" data-chart-choice size="sm" variant="ghost"
        className="h-7 w-full justify-start gap-2 px-2 text-xs" aria-label={`${action} ${label}`}
        disabled={unavailable || Boolean(single?.visible)}
        onClick={() => onChange((current) => single
          ? current.map((study) => study.id === single.id ? { ...study, visible: true } : study)
          : [...current, createIndicator(type, current)])}>
        <span className="size-1.5 shrink-0 rounded-full" style={{ backgroundColor: color }} />
        {label}
        <span className="ml-auto flex items-center gap-1 text-muted-foreground">
          {unavailable ? 'Intraday only' : single ? action : <>{installed.length || null}<Plus size={12} /></>}
        </span>
      </Button>;
    })}
    {!matches.length && <div className="p-2 text-xs text-muted-foreground">No matching indicators.</div>}
  </div>;
}
IndicatorLibrary.propTypes = { indicators: PropTypes.arrayOf(PropTypes.object).isRequired,
  onChange: PropTypes.func.isRequired, intraday: PropTypes.bool.isRequired };

function IndicatorSettings({ study, onSave, label }) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(study);
  const spec = INDICATOR_BY_TYPE[study.type];
  return <Popover open={open} onOpenChange={(value) => { if (value) setDraft(study); setOpen(value); }}>
    <PopoverTrigger asChild><Button type="button" variant="ghost" size="icon" className="terminal-chart-legend-action"
      title={`${label} settings`} aria-label={`${label} settings`}><Settings2 size={12} /></Button></PopoverTrigger>
    <PopoverContent align="start" className="w-52 p-2.5">
      <form className="space-y-2 text-xs" onSubmit={(event) => {
        event.preventDefault();
        onSave({ period: spec.period ? Number(draft.period) : study.period, source: draft.source, color: draft.color });
        setOpen(false);
      }}>
        <div className="font-semibold">{spec.label} settings</div>
        {spec.period && <label className="grid grid-cols-[1fr_minmax(0,6rem)] items-center gap-2">
          Period
          <Input type="number" min={2} max={MAX_INDICATOR_PERIOD} required value={draft.period} className="h-7 text-xs tabular-nums"
            onChange={(event) => setDraft({ ...draft, period: event.target.value })} />
        </label>}
        {spec.source && <div className="grid grid-cols-[1fr_minmax(0,6rem)] items-center gap-2">
          <span>Source</span>
          <Select value={draft.source} onValueChange={(source) => setDraft({ ...draft, source })}>
            <SelectTrigger aria-label="Price source" className="h-7 text-xs"><SelectValue /></SelectTrigger>
            <SelectContent>{Object.entries(INDICATOR_SOURCES).map(([value, name]) => <SelectItem key={value} value={value}>{name}</SelectItem>)}</SelectContent>
          </Select>
        </div>}
        <label className="flex items-center justify-between gap-2">
          {study.type === 'volume' ? 'Label color' : 'Line color'}
          <input type="color" className="h-6 w-10 cursor-pointer rounded border bg-background px-0.5"
            value={draft.color} onChange={(event) => setDraft({ ...draft, color: event.target.value })} />
        </label>
        <Button type="submit" variant="outline" size="sm" className="h-7 w-full text-xs">Apply</Button>
      </form>
    </PopoverContent>
  </Popover>;
}
IndicatorSettings.propTypes = { study: PropTypes.object.isRequired, label: PropTypes.string.isRequired, onSave: PropTypes.func.isRequired };

const lineNames = { bands: ['Middle', 'Upper', 'Lower'], macd: ['MACD', 'Signal', 'Histogram'] };

export function IndicatorLegend({ study, values, onChange }) {
  const label = indicatorLabel(study), VisibilityIcon = study.visible ? Eye : EyeOff;
  const patch = (changes) => onChange((current) => current.map((row) => row.id === study.id ? { ...row, ...changes } : row));
  const visibilityLabel = `${study.visible ? 'Hide' : 'Show'} ${label}`;
  return <div className="terminal-chart-legend-row" style={{ '--indicator-color': study.color }} data-hidden={!study.visible}>
    <span className="terminal-chart-legend-name" title={label}>{label}</span>
    {study.visible && <span className="terminal-chart-legend-values" aria-label={`${label} values`}>
      {values?.length ? values.map((value, index) => <span key={index} title={lineNames[study.type]?.[index]}>
        {Number.isFinite(value) ? formatNumber(value, study.type === 'volume' ? { maximumFractionDigits: 0 } : {}) : '—'}
      </span>) : '—'}
    </span>}
    <span className="terminal-chart-legend-actions">
      <IndicatorSettings study={study} label={label} onSave={patch} />
      <Button type="button" variant="ghost" size="icon" className="terminal-chart-legend-action" title={visibilityLabel}
        aria-label={visibilityLabel} onClick={() => patch({ visible: !study.visible })}><VisibilityIcon size={12} /></Button>
      <Button type="button" variant="ghost" size="icon" className="terminal-chart-legend-action" title={`Remove ${label}`}
        aria-label={`Remove ${label}`} onClick={() => onChange((current) => current.filter(({ id }) => id !== study.id))}><X size={12} /></Button>
    </span>
  </div>;
}
IndicatorLegend.propTypes = { study: PropTypes.object.isRequired, values: PropTypes.arrayOf(PropTypes.number), onChange: PropTypes.func.isRequired };
