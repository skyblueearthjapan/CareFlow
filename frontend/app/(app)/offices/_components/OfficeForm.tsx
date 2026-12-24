'use client';

import { useEffect, useMemo, useRef, useState } from 'react';

import { AddressGeocodeField } from '@/components/AddressGeocodeField';
import { OperatingWeekdaysField } from '@/components/master/OperatingWeekdaysField';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { useCities } from '@/lib/queries/cities';
import type { Office, OfficeCreate } from '@/lib/schemas/office';
import { OfficeCreateSchema } from '@/lib/schemas/office';
import { DEFAULT_OPERATING_WEEKDAYS } from '@/lib/schemas/v2/office';

interface OfficeFormProps {
  initial?: Partial<Office>;
  onSubmit: (values: OfficeCreate) => Promise<void> | void;
  submitting?: boolean;
  error?: unknown;
  submitLabel?: string;
  /**
   * Phase G-46.1: dirty 状態が変わるたびに呼ばれるコールバック。
   * 編集ページの RecordNavigator (onBeforeNavigate) と連携し未保存変更を検知する。
   * 患者/スタッフ編集と同じパターン (= 親が isDirty state を保持して confirm を表示).
   */
  onDirtyChange?: (isDirty: boolean) => void;
}

export function OfficeForm({
  initial,
  onSubmit,
  submitting,
  error,
  submitLabel = '作成',
  onDirtyChange,
}: OfficeFormProps) {
  const [name, setName] = useState(initial?.name ?? '');
  const [code, setCode] = useState(initial?.code ?? '');
  const [address, setAddress] = useState(initial?.address ?? '');
  const [lat, setLat] = useState<string>(initial?.lat?.toString() ?? '');
  const [lng, setLng] = useState<string>(initial?.lng?.toString() ?? '');
  const [prefecture, setPrefecture] = useState(initial?.prefecture ?? '');
  const [note, setNote] = useState(initial?.note ?? '');
  // 0059 の拠点マスタ駆動化: 略称・並び順・カイポケ上の事業所名 (以前は API でしか変えられなかった)。
  const [shortLabel, setShortLabel] = useState(initial?.short_label ?? '');
  const [sortOrder, setSortOrder] = useState<string>(initial?.sort_order?.toString() ?? '');
  const [kaipokeName, setKaipokeName] = useState(initial?.kaipoke_name ?? '');
  const [allowed, setAllowed] = useState<string[]>(initial?.allowed_cities ?? []);
  // 略称を変える・消すときの確認 (保存しようとした内容を控えておく)。
  const [pendingShortChange, setPendingShortChange] = useState<OfficeCreate | null>(null);
  const [cityFilter, setCityFilter] = useState('');
  const [validationMsg, setValidationMsg] = useState<string | null>(null);
  const [kaipokeNameError, setKaipokeNameError] = useState<string | null>(null);
  // Phase G-45: 拠点稼働曜日.
  const [operatingWeekdays, setOperatingWeekdays] = useState<number[]>(
    initial?.operating_weekdays ?? [...DEFAULT_OPERATING_WEEKDAYS],
  );

  // Phase G-46.1: 未保存変更検知用の初期スナップショット.
  // useState の初期化と同じロジックで snapshot を作成し、現在値と JSON 比較する。
  // useRef で一度だけキャプチャするため、 props 変化では更新しない (= 編集ページが
  // mount 後に initial を差し替えないことを前提)。
  const initialSnapshotRef = useRef<string>(
    JSON.stringify({
      name: initial?.name ?? '',
      code: initial?.code ?? '',
      address: initial?.address ?? '',
      lat: initial?.lat?.toString() ?? '',
      lng: initial?.lng?.toString() ?? '',
      prefecture: initial?.prefecture ?? '',
      note: initial?.note ?? '',
      shortLabel: initial?.short_label ?? '',
      sortOrder: initial?.sort_order?.toString() ?? '',
      kaipokeName: initial?.kaipoke_name ?? '',
      allowed: initial?.allowed_cities ?? [],
      operatingWeekdays: initial?.operating_weekdays ?? [...DEFAULT_OPERATING_WEEKDAYS],
    }),
  );

  const isDirty = useMemo(() => {
    const current = JSON.stringify({
      name,
      code,
      address,
      lat,
      lng,
      prefecture,
      note,
      shortLabel,
      sortOrder,
      kaipokeName,
      allowed,
      operatingWeekdays,
    });
    return current !== initialSnapshotRef.current;
  }, [
    name,
    code,
    address,
    lat,
    lng,
    prefecture,
    note,
    shortLabel,
    sortOrder,
    kaipokeName,
    allowed,
    operatingWeekdays,
  ]);

  useEffect(() => {
    onDirtyChange?.(isDirty);
  }, [isDirty, onDirtyChange]);

  const { cities, isLoading: citiesLoading } = useCities({
    search: cityFilter || undefined,
    prefecture: prefecture || undefined,
  });
  // Always fetch the full prefecture list so the datalist works regardless of
  // the active filter. Limit kept small — server returns distinct prefectures
  // implicitly via the city rows.
  //
  // NOTE (Wave 4-C): the previous Phase 5 TODO around `useCities({ ids: [...] })`
  // bulk lookup is now resolved indirectly — selected cities are pulled from
  // the same `allCitiesForPrefectures` array, which scales to the full
  // catalogue (limit 2000) and keeps labels stable across prefecture filters.
  const { cities: allCitiesForPrefectures } = useCities({ limit: 2000 });

  const prefectures = useMemo(() => {
    const set = new Set<string>();
    for (const c of allCitiesForPrefectures) set.add(c.prefecture);
    return Array.from(set).sort();
  }, [allCitiesForPrefectures]);

  // Currently-selected cities: pulled from the unfiltered set so already-saved
  // entries remain visible even when the user filters by another prefecture.
  const selectedCities = useMemo(() => {
    const sel = new Set(allowed);
    return allCitiesForPrefectures.filter((c) => sel.has(c.id));
  }, [allCitiesForPrefectures, allowed]);

  const unselectedCities = useMemo(() => {
    const sel = new Set(allowed);
    return cities.filter((c) => !sel.has(c.id));
  }, [cities, allowed]);

  const toggleCity = (cityId: string) => {
    setAllowed((prev) =>
      prev.includes(cityId) ? prev.filter((x) => x !== cityId) : [...prev, cityId],
    );
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setValidationMsg(null);
    setKaipokeNameError(null);

    if (kaipokeName.trim() === '') {
      setKaipokeNameError('カイポケ上の事業所名を入れてください（カイポケへの送信に要ります）');
      return;
    }

    const sortOrderTrimmed = sortOrder.trim();
    if (sortOrderTrimmed !== '' && !/^-?\d+$/.test(sortOrderTrimmed)) {
      setValidationMsg('並び順は整数で入力してください');
      return;
    }

    const payload: OfficeCreate = {
      name,
      code: code || null,
      address: address || null,
      lat: lat === '' ? null : Number(lat),
      lng: lng === '' ? null : Number(lng),
      prefecture: prefecture || null,
      note: note || null,
      short_label: shortLabel.trim() || null,
      sort_order: sortOrderTrimmed === '' ? null : Number(sortOrderTrimmed),
      kaipoke_name: kaipokeName.trim() || null,
      allowed_cities: allowed,
      // Phase G-45: 稼働曜日.
      operating_weekdays: operatingWeekdays,
    };

    const parsed = OfficeCreateSchema.safeParse(payload);
    if (!parsed.success) {
      setValidationMsg(parsed.error.issues.map((i) => i.message).join(' / '));
      return;
    }
    // 使っている略称を変える・消すと、札・コース表・Excel の表記が一斉に変わり、
    // 前に書き出した Excel (例「津A」) が取り込めなくなる。保存の前に確かめる。
    const prevShort = (initial?.short_label ?? '').trim();
    if (prevShort !== '' && (parsed.data.short_label ?? '') !== prevShort) {
      setPendingShortChange(parsed.data);
      return;
    }
    await onSubmit(parsed.data);
  };

  const confirmShortChange = async () => {
    const data = pendingShortChange;
    setPendingShortChange(null);
    if (data) await onSubmit(data);
  };

  const prevShortLabel = (initial?.short_label ?? '').trim();
  const nextShortLabel =
    (pendingShortChange?.short_label ?? '').trim() || (pendingShortChange?.name ?? '').slice(0, 1);

  return (
    <form className="space-y-4" onSubmit={handleSubmit}>
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Field label="拠点名 *">
          <Input value={name} onChange={(e) => setName(e.target.value)} required />
        </Field>
        <Field label="拠点コード">
          <Input value={code} onChange={(e) => setCode(e.target.value)} />
        </Field>
        <Field label="都道府県">
          <Input
            list="office-prefectures"
            value={prefecture}
            onChange={(e) => setPrefecture(e.target.value)}
            placeholder="例: 東京都"
          />
          <datalist id="office-prefectures">
            {prefectures.map((p) => (
              <option key={p} value={p} />
            ))}
          </datalist>
        </Field>
        <div>
          <Field label="略称">
            <Input
              value={shortLabel}
              onChange={(e) => setShortLabel(e.target.value)}
              maxLength={8}
              placeholder="例: 本"
            />
          </Field>
          <p className="mt-1 text-xs text-text-muted">
            札・コース表・Excel のコース表記（例「本A」）に使う短い名前です。空欄なら拠点名の 1
            文字目を使います。Excel
            の取り込みはこの略称で拠点を見分けるので、使い始めたあとは変えないでください。
          </p>
        </div>
        <div>
          <Field label="並び順">
            <Input
              type="number"
              inputMode="numeric"
              value={sortOrder}
              onChange={(e) => setSortOrder(e.target.value)}
              placeholder="例: 1"
            />
          </Field>
          <p className="mt-1 text-xs text-text-muted">
            画面や Excel で拠点を並べる順です（小さい順）。空欄の拠点は名前順で後ろに並びます。
          </p>
        </div>
        <div>
          <Field label="カイポケ上の事業所名 *">
            <Input
              value={kaipokeName}
              onChange={(e) => setKaipokeName(e.target.value)}
              maxLength={120}
              placeholder="例: 訪問看護ステーション ○○"
            />
          </Field>
          {kaipokeNameError ? (
            <p className="mt-1 text-xs text-error" role="alert">
              {kaipokeNameError}
            </p>
          ) : (
            <p className="mt-1 text-xs text-text-muted">
              カイポケに送る予定の「事業所名」です。カイポケの表記どおりに入れてください（送信に要ります）。
            </p>
          )}
        </div>
      </div>

      <AddressGeocodeField
        mode="controlled"
        address={address}
        lat={lat}
        lng={lng}
        onAddressChange={setAddress}
        onLatChange={setLat}
        onLngChange={setLng}
        addressLabel="拠点住所"
        disabled={submitting}
      />

      <Field label="稼働曜日 *">
        <OperatingWeekdaysField
          value={operatingWeekdays}
          onChange={setOperatingWeekdays}
          disabled={submitting}
        />
        <p className="mt-1 text-xs text-text-muted">
          休業日に設定された曜日は自動算出でその拠点の visit
          を生成しません。サブ拠点で受ける場合は患者マスタの sub_office_id を設定してください。
        </p>
      </Field>

      <Field label="メモ">
        <textarea
          className="flex min-h-[72px] w-full rounded-md border border-border-default bg-bg-base px-3 py-2 text-sm text-text-primary placeholder:text-text-muted focus-visible:outline-none focus-visible:border-brand-primary focus-visible:ring-2 focus-visible:ring-brand-primary-light"
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
      </Field>

      <Field label="担当エリア (cities)">
        {/* W-6 項目5 (PO 要望): 担当エリアの用途を明示する案内文。 */}
        <p className="mb-2 text-xs text-text-muted">
          担当エリアは、新しい患者様を登録するときに、住所からこの拠点を主担当として自動でご案内するための設定です（入口のヒント）。ここに登録した地域の住所であれば、患者登録時に拠点が自動で選ばれます。すでに登録済みの患者様の主担当拠点や、スケジュールの計算には影響しません。
        </p>
        <Input
          placeholder="市区町村を検索"
          value={cityFilter}
          onChange={(e) => setCityFilter(e.target.value)}
        />
        {!prefecture && !cityFilter && (
          <p className="mt-1 text-xs text-status-warning">
            都道府県で絞り込んでください（候補は最大 200 件まで表示）
          </p>
        )}
        <div className="mt-2 max-h-56 overflow-y-auto rounded-md border border-border-default p-2">
          {citiesLoading ? (
            <p className="text-xs text-text-muted">読み込み中...</p>
          ) : cities.length === 0 && allowed.length === 0 ? (
            <p className="text-xs text-text-muted">該当する市区町村がありません</p>
          ) : (
            <>
              {selectedCities.length > 0 && (
                <>
                  <p className="px-2 text-[10px] font-semibold uppercase tracking-wide text-text-muted">
                    選択済み ({selectedCities.length})
                  </p>
                  <ul className="space-y-1 border-b border-border-default pb-2 mb-2">
                    {selectedCities.map((city) => (
                      <li key={`sel-${city.id}`}>
                        <label className="flex cursor-pointer items-center gap-2 rounded px-2 py-1 text-sm hover:bg-bg-muted">
                          <input type="checkbox" checked onChange={() => toggleCity(city.id)} />
                          <span>
                            {city.prefecture} / {city.name}
                          </span>
                        </label>
                      </li>
                    ))}
                  </ul>
                </>
              )}
              {unselectedCities.length > 0 && (
                <ul className="space-y-1">
                  {unselectedCities.slice(0, 200).map((city) => (
                    <li key={city.id}>
                      <label className="flex cursor-pointer items-center gap-2 rounded px-2 py-1 text-sm hover:bg-bg-muted">
                        <input
                          type="checkbox"
                          checked={false}
                          onChange={() => toggleCity(city.id)}
                        />
                        <span>
                          {city.prefecture} / {city.name}
                        </span>
                      </label>
                    </li>
                  ))}
                </ul>
              )}
            </>
          )}
        </div>
        <p className="mt-1 text-xs text-text-muted">選択中: {allowed.length} 件</p>
      </Field>

      {validationMsg && (
        <Alert variant="destructive">
          <AlertTitle>入力エラー</AlertTitle>
          <AlertDescription>{validationMsg}</AlertDescription>
        </Alert>
      )}

      {error instanceof Error && (
        <Alert variant="destructive">
          <AlertTitle>送信に失敗しました</AlertTitle>
          <AlertDescription>{apiErrorMessage(error)}</AlertDescription>
        </Alert>
      )}

      <div className="flex justify-end gap-2">
        <Button type="submit" disabled={submitting}>
          {submitting ? '送信中...' : submitLabel}
        </Button>
      </div>

      <Dialog
        open={pendingShortChange !== null}
        onOpenChange={(open) => {
          if (!open) setPendingShortChange(null);
        }}
      >
        <DialogContent className="max-w-2xl" data-testid="short-label-confirm">
          <DialogHeader>
            <DialogTitle className="text-lg">
              略称を「{prevShortLabel}」から変えますか？
            </DialogTitle>
            <DialogDescription className="text-sm text-text-secondary">
              {(pendingShortChange?.short_label ?? '').trim() === ''
                ? `略称を空欄にすると、拠点名の 1 文字目「${nextShortLabel}」を使います。`
                : `新しい略称は「${nextShortLabel}」です。`}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 text-sm text-text-primary">
            <p>保存すると、次の表示がすべて変わります。</p>
            <ul className="list-disc space-y-1 pl-5">
              <li>
                現場ボード・訪問モニターの札とコース表のコース名（例「{prevShortLabel}A」→「
                {nextShortLabel}A」）
              </li>
              <li>訪問の提案に出るコース名</li>
              <li>患者 Excel のコース欄とプルダウン</li>
            </ul>
            <p className="rounded-md border border-amber-400 bg-amber-50/60 px-3 py-2 text-amber-900">
              変える前に書き出した Excel（「{prevShortLabel}
              A」などのコース）は、取り込むとコースを見分けられなくなります。
              変えたあとに書き出し直してからお使いください。
            </p>
          </div>
          <DialogFooter className="gap-2">
            <Button
              type="button"
              variant="outline"
              className="h-10"
              onClick={() => setPendingShortChange(null)}
            >
              やめる
            </Button>
            <Button
              type="button"
              className="h-10"
              onClick={() => void confirmShortChange()}
              data-testid="short-label-confirm-ok"
            >
              略称を変えて保存する
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </form>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-xs font-medium text-text-secondary">{label}</span>
      {children}
    </label>
  );
}
