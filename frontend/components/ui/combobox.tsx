'use client';

import * as React from 'react';
import { Command as CommandPrimitive } from 'cmdk';
import { Check, ChevronsUpDown, Search, X } from 'lucide-react';

import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/button';
import { inputFocusCls } from '@/components/ui/input';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Badge } from '@/components/ui/badge';
import { matchesSearchText } from '@/lib/search-normalize';

export interface ComboboxOption {
  label: string;
  value: string;
  disabled?: boolean;
  /** ラベルとは別に探す文字 (ふりがな・コードなど)。かなの違いを気にせず当てる。 */
  keywords?: string;
}

interface ComboboxBaseProps {
  options: ComboboxOption[];
  placeholder?: string;
  searchPlaceholder?: string;
  emptyText?: string;
  disabled?: boolean;
  className?: string;
}

interface ComboboxSingleProps extends ComboboxBaseProps {
  multiple?: false;
  value?: string;
  onChange?: (value: string) => void;
  /**
   * 絞り込みの用途で、選んだ値を外せるようにする (onChange('') を呼ぶ)。
   * 値があるとき部品の右端に × を重ね (部品のボタンの外・押すと部品へフォーカスを戻す)、
   * 候補の先頭に clearLabel の項目を出す。選んだ方をもう一度押しても外れる (Enter では外さない)。
   * 外側の箱は部品の幅に合わせて縮むので、幅は className で決める。必ず選ぶ欄では付けない。
   */
  clearable?: boolean;
  /** 先頭の「外す」項目の文言 (既定「すべて」)。 */
  clearLabel?: string;
  /** clearable の外側の箱に足す class (例: 幅いっぱいに広げるなら 'w-full')。 */
  wrapperClassName?: string;
}

interface ComboboxMultipleProps extends ComboboxBaseProps {
  multiple: true;
  value?: string[];
  onChange?: (value: string[]) => void;
}

export type ComboboxProps = ComboboxSingleProps | ComboboxMultipleProps;

const cmdGroupCls =
  'overflow-hidden p-1 text-text-primary [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-xs [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:text-text-muted';

const cmdItemCls =
  'relative flex cursor-default select-none items-center gap-2 rounded-sm px-2 py-1.5 text-sm outline-none data-[selected=true]:bg-bg-muted data-[selected=true]:text-text-primary data-[disabled=true]:pointer-events-none data-[disabled=true]:opacity-50';

/**
 * 部品の枠の光り方は Input・探す欄とそろえる (枠をブランド色・外に薄い輪。レビュー L-4)。
 * Button の既定 (濃い輪＋すき間) を上書きする (cn の後勝ち)。
 */
const triggerFocusCls = cn(inputFocusCls, 'focus-visible:ring-offset-0');

/** 先頭の「外す」項目の内部値 (実在の id と衝突しない)。 */
const CLEAR_ITEM_VALUE = '__combobox_clear__';

/**
 * cmdk filter:
 * Item の value には opt.value (一意 ID) を渡し、検索は opt.label と opt.keywords に対して行う。
 * 同姓同名 (同一 label) でも値の一意性で選択を確定できるようにする。
 * かなの違い (ひらがな／カタカナ・全角／半角・空白) は normalizeForSearch でそろえる。
 * 「外す」項目は探す文字が空のときだけ出す (探している間は「該当なし」を見せるため。
 * 外すのは部品の × でもできる)。
 */
function makeFilter(options: ComboboxOption[]) {
  const byValue = new Map(options.map((o) => [o.value, o]));
  return (value: string, search: string): number => {
    if (value === CLEAR_ITEM_VALUE) return search.trim() ? 0 : 1;
    const opt = byValue.get(value);
    if (!opt) return 0;
    return matchesSearchText(search, [opt.label, opt.keywords]) ? 1 : 0;
  };
}

export function Combobox(props: ComboboxProps) {
  const {
    options,
    placeholder = '選択してください',
    searchPlaceholder = '検索...',
    emptyText = '該当なし',
    disabled,
    className,
  } = props;
  const [open, setOpen] = React.useState(false);
  const [search, setSearch] = React.useState('');
  const triggerRef = React.useRef<HTMLButtonElement>(null);
  // Enter で選んだか (クリックとの違い)。Enter は選んでいる方に当たっても外さない。
  const pickedByEnter = React.useRef(false);

  const handleOpenChange = React.useCallback((next: boolean) => {
    setOpen(next);
    if (!next) {
      setSearch('');
    }
  }, []);

  const filter = React.useMemo(() => makeFilter(options), [options]);
  const labelMap = React.useMemo(() => new Map(options.map((o) => [o.value, o.label])), [options]);

  if (props.multiple) {
    const selected = props.value ?? [];

    const toggle = (value: string) => {
      const next = selected.includes(value)
        ? selected.filter((v) => v !== value)
        : [...selected, value];
      props.onChange?.(next);
    };

    const remove = (value: string) => {
      props.onChange?.(selected.filter((v) => v !== value));
    };

    return (
      <Popover open={open} onOpenChange={handleOpenChange}>
        <PopoverTrigger asChild>
          <Button
            type="button"
            variant="outline"
            role="combobox"
            aria-expanded={open}
            disabled={disabled}
            className={cn(
              'w-full justify-between min-h-10 h-auto py-1.5',
              triggerFocusCls,
              !selected.length && 'text-text-muted',
              className,
            )}
          >
            <span className="flex flex-wrap gap-1">
              {selected.length === 0
                ? placeholder
                : selected.map((v) => {
                    const label = labelMap.get(v) ?? v;
                    return (
                      <span key={v} className="inline-flex items-center gap-1">
                        <Badge variant="secondary">{label}</Badge>
                        <button
                          type="button"
                          aria-label={`${label}を削除`}
                          onClick={(e) => {
                            e.stopPropagation();
                            remove(v);
                          }}
                          className="inline-flex h-4 w-4 items-center justify-center rounded-sm opacity-70 hover:opacity-100 focus:outline-none focus:ring-2 focus:ring-brand-primary"
                        >
                          <X className="h-3 w-3" />
                        </button>
                      </span>
                    );
                  })}
            </span>
            <ChevronsUpDown className="ml-2 h-4 w-4 shrink-0 opacity-50" />
          </Button>
        </PopoverTrigger>
        <PopoverContent className="w-[--radix-popover-trigger-width] p-0">
          <CommandPrimitive
            filter={filter}
            className="flex h-full w-full flex-col overflow-hidden rounded-md bg-bg-base text-text-primary"
          >
            <div className="flex items-center border-b border-border-default px-3">
              <Search className="mr-2 h-4 w-4 shrink-0 opacity-50" />
              <CommandPrimitive.Input
                value={search}
                onValueChange={setSearch}
                placeholder={searchPlaceholder}
                className="flex h-10 w-full rounded-md bg-transparent py-3 text-sm outline-none placeholder:text-text-muted disabled:cursor-not-allowed disabled:opacity-50"
              />
            </div>
            <CommandPrimitive.List className="max-h-[300px] overflow-y-auto overflow-x-hidden">
              <CommandPrimitive.Empty className="py-6 text-center text-sm text-text-muted">
                {emptyText}
              </CommandPrimitive.Empty>
              <CommandPrimitive.Group className={cmdGroupCls}>
                {options.map((opt) => {
                  const isSelected = selected.includes(opt.value);
                  return (
                    <CommandPrimitive.Item
                      key={opt.value}
                      value={opt.value}
                      disabled={opt.disabled}
                      onSelect={() => toggle(opt.value)}
                      className={cmdItemCls}
                    >
                      <div
                        className={cn(
                          'flex h-4 w-4 items-center justify-center rounded-sm border border-border-default',
                          isSelected
                            ? 'bg-brand-primary text-white border-brand-primary'
                            : 'opacity-50',
                        )}
                      >
                        {isSelected ? <Check className="h-3 w-3" /> : null}
                      </div>
                      <span>{opt.label}</span>
                    </CommandPrimitive.Item>
                  );
                })}
              </CommandPrimitive.Group>
            </CommandPrimitive.List>
          </CommandPrimitive>
        </PopoverContent>
      </Popover>
    );
  }

  // single-select
  const value = props.value;
  const { clearable = false, clearLabel = 'すべて', wrapperClassName } = props;
  const selectedLabel = options.find((o) => o.value === value)?.label;
  const canClear = clearable && !!value && !disabled;
  // 開いたとき光らせる候補：選んでいる方、無ければ先頭の本物の候補 (「すべて」ではなく)。
  // 開いてすぐ Enter を押しても外れないようにする (レビュー L-2)。
  const initialHighlight = clearable ? value || options.find((o) => !o.disabled)?.value : undefined;

  const select = (next: string) => {
    props.onChange?.(next);
    handleOpenChange(false);
  };
  const clearFromOutside = () => {
    props.onChange?.('');
    handleOpenChange(false);
    triggerRef.current?.focus();
  };

  const triggerButton = (
    <PopoverTrigger asChild>
      <Button
        ref={triggerRef}
        type="button"
        variant="outline"
        role="combobox"
        aria-expanded={open}
        disabled={disabled}
        className={cn(
          'w-full justify-between',
          triggerFocusCls,
          !value && 'text-text-muted',
          className,
          // 外す × (外側に重ねる) の場所を空けておく。値の有無で文字の位置が動かないよう常に。
          clearable && 'pr-8',
        )}
      >
        <span className="truncate">{selectedLabel ?? placeholder}</span>
        <ChevronsUpDown className="ml-2 h-4 w-4 shrink-0 opacity-50" />
      </Button>
    </PopoverTrigger>
  );

  return (
    <Popover open={open} onOpenChange={handleOpenChange}>
      {clearable ? (
        // × はボタンの中に置けない (入れ子の操作部品になる) ので、外側の箱に重ねる。
        // 幅は className (部品の側) で決まり、箱はそれに合わせて縮む。
        <div className={cn('relative inline-flex max-w-full', wrapperClassName)}>
          {triggerButton}
          {canClear ? (
            <button
              type="button"
              aria-label="選んだ方を外す"
              data-testid="combobox-clear"
              onClick={clearFromOutside}
              className="absolute right-1 top-1/2 inline-flex h-6 w-6 -translate-y-1/2 items-center justify-center rounded-sm text-text-muted hover:text-text-primary focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-primary"
            >
              <X className="h-4 w-4" aria-hidden="true" />
            </button>
          ) : null}
        </div>
      ) : (
        triggerButton
      )}
      <PopoverContent className="w-[--radix-popover-trigger-width] p-0">
        <CommandPrimitive
          filter={filter}
          defaultValue={initialHighlight}
          onKeyDown={(e) => {
            if (e.key !== 'Enter') return;
            pickedByEnter.current = true;
            // cmdk は Enter の中で同期に onSelect を呼ぶので、その後に戻す。
            queueMicrotask(() => {
              pickedByEnter.current = false;
            });
          }}
          className="flex h-full w-full flex-col overflow-hidden rounded-md bg-bg-base text-text-primary"
        >
          <div className="flex items-center border-b border-border-default px-3">
            <Search className="mr-2 h-4 w-4 shrink-0 opacity-50" />
            <CommandPrimitive.Input
              value={search}
              onValueChange={setSearch}
              placeholder={searchPlaceholder}
              className="flex h-10 w-full rounded-md bg-transparent py-3 text-sm outline-none placeholder:text-text-muted disabled:cursor-not-allowed disabled:opacity-50"
            />
          </div>
          <CommandPrimitive.List className="max-h-[300px] overflow-y-auto overflow-x-hidden">
            <CommandPrimitive.Empty className="py-6 text-center text-sm text-text-muted">
              {emptyText}
            </CommandPrimitive.Empty>
            <CommandPrimitive.Group className={cmdGroupCls}>
              {clearable ? (
                <CommandPrimitive.Item
                  key={CLEAR_ITEM_VALUE}
                  value={CLEAR_ITEM_VALUE}
                  onSelect={() => select('')}
                  className={cmdItemCls}
                >
                  <Check className={cn('mr-2 h-4 w-4', value ? 'opacity-0' : 'opacity-100')} />
                  {clearLabel}
                </CommandPrimitive.Item>
              ) : null}
              {options.map((opt) => (
                <CommandPrimitive.Item
                  key={opt.value}
                  value={opt.value}
                  disabled={opt.disabled}
                  // 絞り込みの用途では、選んだ方をもう一度押すと外れる。
                  // Enter (開いてすぐは選んでいる方が光っている) では外さない。
                  onSelect={() =>
                    select(
                      clearable && value === opt.value && !pickedByEnter.current ? '' : opt.value,
                    )
                  }
                  className={cmdItemCls}
                >
                  <Check
                    className={cn(
                      'mr-2 h-4 w-4',
                      value === opt.value ? 'opacity-100' : 'opacity-0',
                    )}
                  />
                  {opt.label}
                </CommandPrimitive.Item>
              ))}
            </CommandPrimitive.Group>
          </CommandPrimitive.List>
        </CommandPrimitive>
      </PopoverContent>
    </Popover>
  );
}
Combobox.displayName = 'Combobox';
