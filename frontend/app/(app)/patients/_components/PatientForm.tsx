/**
 * Shared form for new/edit patient pages.
 *
 * - react-hook-form + zodResolver(patientFormSchema)
 * - Sections: 基本情報 / 住所 / 保険・拠点 / 訪問条件 / 週間パターン / 備考
 * - 住所は「保険証の住所」と「実際の訪問先」の 2 つ (設計 2026-10-22)。
 * - 住所の下に「連絡先」カード (管理者だけ・contacts-phone-email-design-2026-11-05 §7)。
 *   中身はページが持ち、患者の保存の後にページが PUT する。
 * - Re-used by `patients/new/page.tsx` and `patients/[id]/edit/page.tsx`.
 *
 * v2 (W1-BE1): backend は §4.1 の 16 項目のみ受け付ける。
 * 削除済み (form から除去): age / required_staff_count / ng_time_start /
 * ng_time_end / area / ng_staff_ids / preferred_staff_ids / specified_type /
 * continuous_request。
 */
'use client';

import * as React from 'react';
import { Controller, useForm, type Resolver, type SubmitHandler } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';

import { AddressGeocodeField } from '@/components/AddressGeocodeField';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Checkbox } from '@/components/ui/checkbox';
import { OfficeCombobox } from '@/components/master/OfficeCombobox';
import { PatientNgStaffSection } from '@/components/patients/PatientNgStaffSection';
import { PatientContactsCard } from '@/components/patients/PatientContactsCard';
import { SameAddressLinksSection } from '@/components/patients/SameAddressLinksSection';
import { SpecialVisitWeekDialog } from '@/components/schedule/v2/SpecialVisitWeekDialog';
import {
  INSURANCE_LABEL,
  INSURANCE_OPTIONS,
  SEX_LABEL,
  SEX_OPTIONS,
  SEX_RESTRICTION_LABEL,
  SEX_RESTRICTION_OPTIONS,
  STATUS_LABEL,
  STATUS_OPTIONS,
  VISIT_CATEGORY_LABEL,
  VISIT_CATEGORY_OPTIONS,
  emptyPatientFormValues,
  isSchedulableStatus,
  patientFormSchema,
  type PatientFormValues,
} from '@/lib/schemas/patient';
import {
  useResolveOffice,
  useOffices,
  useAddOfficeAreaCity,
  useDismissAreaPrompt,
} from '@/lib/queries/offices';
import { useGeocode } from '@/lib/queries/geocoding';
import { googleMapsPlaceUrl } from '@/lib/maps';
import type { OfficeResolveResponse } from '@/lib/schemas/office';
import { toast } from '@/components/ui/sonner';
import type { ContactDraft } from '@/lib/contacts/patientContacts';

import { WeeklyPatternEditor } from './WeeklyPatternEditor';

export interface PatientFormHandle {
  /** フォームを強制送信する (EditPageStickyBar の「更新」ボタン用) */
  submitForm: () => void;
  /** フォームを初期値にリセットする (EditPageStickyBar の「破棄」ボタン用) */
  resetForm: () => void;
}

interface PatientFormProps {
  /** Pre-filled values (edit mode). */
  defaultValues?: PatientFormValues;
  /** Submit handler — receives validated form values. */
  onSubmit: (values: PatientFormValues) => Promise<void> | void;
  /** Called by Cancel button (defaults to history.back). */
  onCancel?: () => void;
  /** Submission state, drives button disabled + label. */
  submitting?: boolean;
  /** Optional API error to surface above the form. */
  errorMessage?: string | null;
  /** Submit button label (default "保存"). */
  submitLabel?: string;
  /**
   * isDirty 状態が変わるたびに呼ばれるコールバック (W10-FE3: sticky bar 用)。
   * 親がバーを制御する場合に使う。
   */
  onDirtyChange?: (isDirty: boolean) => void;
  /** フォームのメソッドを親から呼び出すための ref (W10-FE3: sticky bar 用) */
  formRef?: React.Ref<PatientFormHandle>;
  /**
   * Phase G-21: 対象患者の ID. 指定時のみ「訪問条件」Card 内に
   * <SameAddressLinksSection /> / <PatientNgStaffSection /> を描画する
   * (新規作成画面では undefined → 非表示。保存後に設定してもらう).
   */
  patientId?: string;
  /**
   * 訪問頻度 (biweekly-monthly-design-2026-10-30.md §4): フォームの頻度
   * (weekly_pattern.visit_frequency・保存前) が変わるたびに呼ばれる。
   * 編集画面が固定訪問の枠の欄に「先に患者を保存して」と添えるために使う。
   */
  onVisitFrequencyChange?: (visitFrequency: string | null) => void;
  /**
   * 連絡先 (管理者だけ)。渡したときだけ「住所」の下にカードを出す。
   * 中身と保存はページが持つ (患者の保存が成功した後に PUT)。
   */
  contacts?: {
    value: ContactDraft[];
    onChange: (next: ContactDraft[]) => void;
    errorMessage?: string | null;
    onRetry?: () => void;
    retrying?: boolean;
  };
}

export function PatientForm({
  defaultValues,
  onSubmit,
  onCancel,
  submitting = false,
  errorMessage = null,
  submitLabel = '保存',
  onDirtyChange,
  formRef,
  patientId,
  onVisitFrequencyChange,
  contacts,
}: PatientFormProps) {
  const form = useForm<PatientFormValues>({
    // `patientFormSchema` matches the structured/checkbox shape react-hook-form
    // actually binds to (weekly_pattern: WeeklyPattern dict, special_week:
    // boolean). The wire-shape conversion happens in `prepareFormPayload`
    // before the create/update schemas validate the payload.
    resolver: zodResolver(patientFormSchema) as Resolver<PatientFormValues>,
    defaultValues: defaultValues ?? emptyPatientFormValues,
    mode: 'onBlur',
  });

  const {
    register,
    handleSubmit,
    control,
    reset,
    setValue,
    getValues,
    watch,
    formState: { errors, isDirty },
  } = form;

  // ── W12-FE: 住所から主担当拠点を自動判定 ───────────────────────────────────
  /** 'auto': 住所変更に応じて primary_office_id を自動セット
   *  'manual': ユーザーが手動で選択した → 以降は自動セットしない
   *
   * W-6 項目4: 編集モード (defaultValues に primary_office_id が既に入っている) では
   * 'manual' 初期化する。これにより編集ページを開いた直後の住所 watch 初回発火で、
   * 手動設定済みの主担当拠点が resolve 結果に上書きされるのを防ぐ。
   * 新規作成 / 拠点未設定の患者は従来どおり 'auto' (住所から自動ご案内)。 */
  const [officeMode, setOfficeMode] = React.useState<'auto' | 'manual'>(() =>
    defaultValues?.primary_office_id ? 'manual' : 'auto',
  );
  const [resolveResult, setResolveResult] = React.useState<OfficeResolveResponse | null>(null);
  const resolveMut = useResolveOffice();

  const watchedAddress = watch('address');
  const watchedName = watch('name');
  /** 保険・訪問看護区分・主担当拠点は、稼働中のときだけ必須 (カイポケへの送信に要る)。 */
  const requiredForSend = isSchedulableStatus(watch('status'));
  const watchedInsuranceAddress = watch('insurance_address');
  const visitSame = watch('visit_same_as_insurance') !== false;
  const watchedLat = watch('lat');
  const watchedLng = watch('lng');

  // ── 住所 2 つ (設計 2026-10-22 §4-1) ──────────────────────────────────────────
  // 「同じ」の間は訪問先 = 保険証の住所。拠点の自動判定・送る中身は訪問先 (address) を見る。
  React.useEffect(() => {
    if (!visitSame) return;
    const next = watchedInsuranceAddress ?? '';
    if ((getValues('address') ?? '') !== next) {
      setValue('address', next, { shouldDirty: true });
    }
  }, [visitSame, watchedInsuranceAddress, getValues, setValue]);

  /**
   * 「別の場所」で入れた訪問先。「同じ」へ切り替えて戻したときに元に戻す。
   * null のときは今の住所と位置のまま「別の場所」を始める (欄を空にしない)。
   */
  const separateVisitRef = React.useRef<Pick<PatientFormValues, 'address' | 'lat' | 'lng'> | null>(
    defaultValues && defaultValues.visit_same_as_insurance === false
      ? { address: defaultValues.address, lat: defaultValues.lat, lng: defaultValues.lng }
      : null,
  );

  // 「同じ」のときの位置: どの保険証の住所について決まったか (古い座標を「住所から自動」と見せない)。
  // 開いた時点で「同じ」かつ位置がある方は、その住所の位置として決まっている扱い。
  const trimmedInsurance = (watchedInsuranceAddress ?? '').trim();
  const [samePosition, setSamePosition] = React.useState<{
    for: string;
    status: 'ok' | 'loading' | 'notfound';
  }>(() =>
    defaultValues &&
    defaultValues.visit_same_as_insurance !== false &&
    defaultValues.lat !== '' &&
    defaultValues.lng !== ''
      ? { for: (defaultValues.insurance_address ?? '').trim(), status: 'ok' }
      : { for: '', status: 'loading' },
  );
  const samePositionRef = React.useRef(samePosition);
  samePositionRef.current = samePosition;
  const [positionBlockMessage, setPositionBlockMessage] = React.useState<string | null>(null);
  const geocodeMut = useGeocode();
  const geocodeTargetRef = React.useRef<string | null>(null);

  React.useEffect(() => {
    geocodeTargetRef.current = visitSame ? trimmedInsurance : null;
    if (!visitSame || !trimmedInsurance) return;
    const cur = samePositionRef.current;
    if (cur.for === trimmedInsurance && cur.status !== 'loading') return;
    setSamePosition({ for: trimmedInsurance, status: 'loading' });
    const target = trimmedInsurance;
    const timer = setTimeout(() => {
      geocodeMut.mutate(
        { address: target },
        {
          onSuccess: (res) => {
            if (geocodeTargetRef.current !== target) return;
            setValue('lat', String(res.lat), { shouldValidate: true, shouldDirty: true });
            setValue('lng', String(res.lng), { shouldValidate: true, shouldDirty: true });
            setSamePosition({ for: target, status: 'ok' });
          },
          onError: () => {
            if (geocodeTargetRef.current !== target) return;
            // 見つからない → 古い位置を送らないよう空にする。
            setValue('lat', '', { shouldDirty: true });
            setValue('lng', '', { shouldDirty: true });
            setSamePosition({ for: target, status: 'notfound' });
          },
        },
      );
    }, 800);
    return () => clearTimeout(timer);
    // geocodeMut は hook の間は同じものとして扱う (毎回の描画で求め直さない)。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visitSame, trimmedInsurance, setValue]);

  const sameStatus: 'ok' | 'loading' | 'notfound' =
    samePosition.for === trimmedInsurance ? samePosition.status : 'loading';
  /** 「同じ」で保険証の住所があるのに位置が決まっていない (保存を止める)。 */
  const samePositionPending = visitSame && trimmedInsurance !== '' && sameStatus !== 'ok';

  React.useEffect(() => {
    if (!samePositionPending) setPositionBlockMessage(null);
  }, [samePositionPending]);

  const switchVisitSame = (same: boolean) => {
    if (same === visitSame) return;
    const opts = { shouldDirty: true } as const;
    if (same) {
      separateVisitRef.current = {
        address: getValues('address') ?? '',
        lat: getValues('lat') ?? '',
        lng: getValues('lng') ?? '',
      };
      // 位置は保険証の住所から求め直す (別の場所の位置を送らない)。決まるまで保存は止まる。
      setValue('lat', '', opts);
      setValue('lng', '', opts);
      setSamePosition({ for: '', status: 'loading' });
    } else {
      const prev = separateVisitRef.current;
      if (prev) {
        setValue('address', prev.address, opts);
        setValue('lat', prev.lat, opts);
        setValue('lng', prev.lng, opts);
      }
    }
    setValue('visit_same_as_insurance', same, opts);
  };

  const insuranceMissing =
    !(watchedInsuranceAddress ?? '').trim() && !visitSame && !!(watchedAddress ?? '').trim();
  const separateMapUrl = googleMapsPlaceUrl(watchedAddress);

  // ── 特別訪問週間 (special-visit-week) ────────────────────────────────────────
  // 編集モード (= patientId が渡されている既存患者) でのみ導線を出す。
  // 新規作成では患者 ID がまだ無く期間を作れないためボタン自体を出さない。
  // ダイアログは開いたときにだけマウントする (クエリを無駄に走らせない)。
  const [specialWeekOpen, setSpecialWeekOpen] = React.useState(false);

  // ── W-7: 地域ルールの学習 (未カバー地域を手動選択した瞬間に一度だけ聞く) ──────
  const watchedOfficeId = watch('primary_office_id');
  const { offices } = useOffices({ limit: 500 });
  const addAreaCityMut = useAddOfficeAreaCity();
  const dismissAreaMut = useDismissAreaPrompt();
  /** このセッション中に登録/却下して閉じた City id (再表示しないため) */
  const [handledCityIds, setHandledCityIds] = React.useState<Set<string>>(() => new Set());

  const selectedOfficeName = React.useMemo(
    () => offices.find((o) => o.id === watchedOfficeId)?.name ?? '',
    [offices, watchedOfficeId],
  );

  const matchedCity = resolveResult?.matched_city ?? null;
  // 発火4条件: confidence=none × City 特定済 × 未却下 × 手動で拠点選択済
  const showRegionCallout =
    resolveResult?.confidence === 'none' &&
    matchedCity != null &&
    resolveResult.prompt_dismissed !== true &&
    officeMode === 'manual' &&
    !!watchedOfficeId &&
    !handledCityIds.has(matchedCity.id);

  const closeRegionCallout = React.useCallback((cityId: string) => {
    setHandledCityIds((prev) => {
      const next = new Set(prev);
      next.add(cityId);
      return next;
    });
  }, []);

  const handleRegisterRegion = React.useCallback(async () => {
    if (!matchedCity || !watchedOfficeId) return;
    try {
      await addAreaCityMut.mutateAsync({ officeId: watchedOfficeId, cityId: matchedCity.id });
      toast.success(
        `${matchedCity.name}を${selectedOfficeName || 'この拠点'}の担当地域に登録しました。次からこの地域は自動で振り分けられます。`,
      );
      closeRegionCallout(matchedCity.id);
    } catch (e) {
      const msg = e instanceof Error ? e.message : '不明なエラー';
      // callout は残して再試行できるようにする
      toast.error(`担当地域の登録に失敗しました: ${msg}`);
    }
  }, [matchedCity, watchedOfficeId, selectedOfficeName, addAreaCityMut, closeRegionCallout]);

  const handleDismissRegion = React.useCallback(async () => {
    if (!matchedCity) return;
    try {
      await dismissAreaMut.mutateAsync(matchedCity.id);
      closeRegionCallout(matchedCity.id);
    } catch (e) {
      const msg = e instanceof Error ? e.message : '不明なエラー';
      toast.error(`設定の保存に失敗しました: ${msg}`);
    }
  }, [matchedCity, dismissAreaMut, closeRegionCallout]);
  // ── /W-7 ─────────────────────────────────────────────────────────────────────

  // M-1 fix: officeMode を ref で参照することで debounce タイマー中の手動選択を反映する
  // (タイマー設定時点の officeMode を closure に閉じ込めると、debounce 中にユーザーが
  // OfficeCombobox を手動変更しても タイマー発火時に '古い auto' のままで自動上書きしてしまう)
  const officeModeRef = React.useRef(officeMode);
  React.useEffect(() => {
    officeModeRef.current = officeMode;
  }, [officeMode]);

  React.useEffect(() => {
    const address = watchedAddress?.trim();
    if (!address) {
      setResolveResult(null);
      return;
    }
    const timer = setTimeout(() => {
      void (async () => {
        try {
          const result = await resolveMut.mutateAsync(address);
          setResolveResult(result);
          // 自動セット: officeMode='auto' かつ confidence !== 'none' のみ
          // ref 経由で最新値を読み、debounce 中の手動切替も尊重する
          if (
            officeModeRef.current === 'auto' &&
            result.confidence !== 'none' &&
            result.office_id
          ) {
            setValue('primary_office_id', result.office_id, { shouldDirty: true });
          }
        } catch {
          // silent — best-effort, ユーザー手動選択にフォールバック
        }
      })();
    }, 600);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [watchedAddress]);
  // ── /W12-FE ────────────────────────────────────────────────────────────────

  const submitHandler: SubmitHandler<PatientFormValues> = async (values) => {
    // 「同じ」で保険証の住所の位置が決まっていないまま送らない (古い・別の場所の位置を防ぐ)。
    if (samePositionPending) {
      setPositionBlockMessage(
        sameStatus === 'loading'
          ? '保険証の住所の位置を調べています。少し待ってから、もう一度押してください。'
          : '保険証の住所の位置が決まっていません。住所を確かめるか、『別の場所』で緯度・経度を入れてください。',
      );
      return;
    }
    await onSubmit(values);
  };

  // isDirty が変わるたびに親へ通知する
  React.useEffect(() => {
    onDirtyChange?.(isDirty);
  }, [isDirty, onDirtyChange]);

  // 保存前の頻度を親へ知らせる (固定訪問の枠の欄の注意書き用)。
  const watchedVisitFrequency = watch('weekly_pattern')?.visit_frequency ?? null;
  React.useEffect(() => {
    onVisitFrequencyChange?.(watchedVisitFrequency);
  }, [watchedVisitFrequency, onVisitFrequencyChange]);

  // 外部から submit / reset を呼べるように ref を公開する
  React.useImperativeHandle(formRef, () => ({
    submitForm: () => {
      void handleSubmit(submitHandler)();
    },
    resetForm: () => {
      reset(defaultValues ?? emptyPatientFormValues);
      // リセット時に自動判定モードに戻す
      setOfficeMode('auto');
      setResolveResult(null);
    },
  }));

  return (
    <form onSubmit={handleSubmit(submitHandler)} className="space-y-6">
      {errorMessage ? (
        <Alert variant="destructive">
          <AlertTitle>保存に失敗しました</AlertTitle>
          <AlertDescription>{errorMessage}</AlertDescription>
        </Alert>
      ) : null}

      <Card className="p-5 space-y-4">
        <h2 className="font-serif text-lg font-bold text-text-primary">基本情報</h2>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {/* Phase G-86: 患者コードは任意 (空欄で backend が自動採番)。 */}
          <Field label="患者コード" hint="任意・空欄で自動採番" error={errors.code?.message}>
            <Input {...register('code')} placeholder="空欄で自動採番" />
          </Field>
          <Field label="氏名" required error={errors.name?.message}>
            <Input {...register('name')} placeholder="例: 山田 太郎" />
          </Field>
          <Field label="カナ" error={errors.kana?.message}>
            <Input {...register('kana')} placeholder="ヤマダ タロウ" />
          </Field>
          <Field label="性別" error={errors.sex?.message}>
            <SelectInput
              {...register('sex')}
              options={[['', '--'], ...SEX_OPTIONS.map((v) => [v, SEX_LABEL[v]] as const)]}
            />
          </Field>
          <Field label="状態" error={errors.status?.message}>
            <SelectInput
              {...register('status')}
              options={STATUS_OPTIONS.map((v) => [v, STATUS_LABEL[v]] as const)}
            />
          </Field>
        </div>
      </Card>

      <Card className="p-5 space-y-4">
        <h2 className="font-serif text-lg font-bold text-text-primary">住所</h2>
        <label className="flex flex-col gap-1 text-sm">
          <span className="font-medium text-text-secondary">保険証の住所</span>
          <Input
            {...register('insurance_address')}
            data-testid="insurance-address-input"
            placeholder="例: 千葉県千葉市花見川区こてはし台1-2-3"
            disabled={submitting}
          />
          <span className="text-xs text-text-muted">
            レセプトに使う住所です。カイポケと同じ住所を入れます。
          </span>
        </label>
        {insuranceMissing ? (
          <p
            className="rounded-md border border-border-warning bg-warning-bg px-3 py-2 text-xs text-warning-strong"
            data-testid="insurance-address-missing"
          >
            ⚠
            保険証の住所が未記入です。レセプトに使う住所なので、カイポケと同じ住所を入れてください。
          </p>
        ) : null}

        <div className="flex flex-col gap-1 text-sm">
          <span className="font-medium text-text-secondary">実際の訪問先</span>
          <div
            role="group"
            aria-label="実際の訪問先"
            className="inline-flex w-fit max-w-full divide-x divide-border-default overflow-hidden rounded-md border border-border-default"
          >
            {(
              [
                [true, '保険証の住所と同じ'],
                [false, '別の場所'],
              ] as const
            ).map(([same, label]) => (
              <button
                key={label}
                type="button"
                aria-pressed={visitSame === same}
                onClick={() => switchVisitSame(same)}
                disabled={submitting}
                className={`px-3 py-1.5 text-sm ${
                  visitSame === same
                    ? 'bg-brand-primary/10 font-bold text-brand-primary'
                    : 'bg-bg-base text-text-primary hover:bg-bg-muted'
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        {visitSame ? (
          <SameAsInsurancePane
            address={watchedInsuranceAddress ?? ''}
            lat={watchedLat ?? ''}
            lng={watchedLng ?? ''}
            status={sameStatus}
          />
        ) : (
          <div className="space-y-2" data-testid="visit-separate-pane">
            <AddressGeocodeField
              mode="rhf"
              formMethods={form}
              addressFieldName="address"
              latFieldName="lat"
              lngFieldName="lng"
              addressLabel="訪問先の住所"
              disabled={submitting}
            />
            <p className="text-xs text-text-muted">
              入院・施設・ご家族の家など、実際に伺う場所。空のまま保存すると「保険証の住所と同じ」に戻ります。
            </p>
            {separateMapUrl ? (
              <a
                href={separateMapUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="text-xs text-brand-primary underline"
              >
                地図で見る
              </a>
            ) : null}
          </div>
        )}
        {positionBlockMessage ? (
          <p className="text-xs text-error" data-testid="same-position-block">
            {positionBlockMessage}
          </p>
        ) : null}
        {(errors.insurance_address?.message ||
          errors.address?.message ||
          errors.lat?.message ||
          errors.lng?.message) && (
          <p className="text-xs text-error">
            {errors.insurance_address?.message ??
              errors.address?.message ??
              errors.lat?.message ??
              errors.lng?.message}
          </p>
        )}
        <p className="rounded-md bg-info-bg px-3 py-2 text-xs text-info-strong">
          ⓘ QR の「場所違い」の判定、移動時間、ならし、地図のリンクは、
          <b>実際の訪問先</b>で計算します。
        </p>
      </Card>

      {contacts ? (
        <PatientContactsCard
          value={contacts.value}
          onChange={contacts.onChange}
          patientName={watchedName ?? ''}
          disabled={submitting}
          errorMessage={contacts.errorMessage}
          onRetry={contacts.onRetry}
          retrying={contacts.retrying}
        />
      ) : null}

      <Card className="p-5 space-y-4">
        <h2 className="font-serif text-lg font-bold text-text-primary">保険・拠点</h2>
        <p className="text-xs text-text-muted">
          状態が「稼働中」のときは、3 つともカイポケへの送信に要ります。
        </p>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <Field label="保険区分" required={requiredForSend} error={errors.insurance?.message}>
            <SelectInput
              {...register('insurance')}
              options={[
                ['', '--'],
                ...INSURANCE_OPTIONS.map((v) => [v, INSURANCE_LABEL[v]] as const),
              ]}
            />
          </Field>
          {/* 訪問看護区分 (kaipoke-service-content-design.md §1-1)。
              カイポケ「サービス内容」のベースを決める分岐キー。 */}
          <Field
            label="訪問看護区分"
            required={requiredForSend}
            error={errors.visit_category?.message}
            hint="カイポケのサービス内容に反映されます"
          >
            <SelectInput
              {...register('visit_category')}
              data-testid="visit-category-select"
              options={[
                ...(defaultValues?.visit_category ? [] : [['', '選んでください'] as const]),
                ...VISIT_CATEGORY_OPTIONS.map((v) => [v, VISIT_CATEGORY_LABEL[v]] as const),
              ]}
            />
          </Field>
          <Field
            label="主担当拠点"
            required={requiredForSend}
            error={errors.primary_office_id?.message}
          >
            <Controller
              control={control}
              name="primary_office_id"
              render={({ field }) => (
                <OfficeCombobox
                  value={field.value ?? ''}
                  onChange={(v) => {
                    field.onChange(v);
                    // ユーザーが手動選択 → 以降は住所変更で自動セットしない
                    setOfficeMode('manual');
                  }}
                  disabled={submitting}
                />
              )}
            />
            {/* W12-FE: 自動判定ヒント */}
            {resolveResult && officeMode === 'auto' && resolveResult.confidence !== 'none' && (
              <p className="text-xs text-text-muted">
                🏢 拠点エリア: {resolveResult.office_name} (自動判定: {resolveResult.confidence})
              </p>
            )}
            {resolveResult && resolveResult.confidence === 'none' && (
              <p className="text-xs text-warning">⚠ 拠点エリア外: 手動で選択してください</p>
            )}
            {/* W-7: 地域ルールの学習 — 静かなインフォ調の呼びかけ (アンバー系) */}
            {showRegionCallout && matchedCity && (
              <div
                data-testid="region-rule-callout"
                className="mt-2 rounded-md border border-border-warning bg-warning-bg p-3 text-xs text-warning-strong"
              >
                <p className="leading-relaxed">
                  この地域（{matchedCity.name}）は、まだどの拠点の担当エリアにも登録されていません。
                  {selectedOfficeName || '選択中の拠点'}
                  の担当地域として登録しますか？ 次からこの地域の患者様は自動で振り分けられます。
                </p>
                <div className="mt-2 flex items-center gap-2">
                  <Button
                    type="button"
                    size="sm"
                    data-testid="region-rule-register"
                    disabled={addAreaCityMut.isPending}
                    onClick={() => void handleRegisterRegion()}
                  >
                    担当地域に登録する
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    data-testid="region-rule-dismiss"
                    disabled={dismissAreaMut.isPending}
                    onClick={() => void handleDismissRegion()}
                  >
                    今回だけ
                  </Button>
                </div>
              </div>
            )}
            {officeMode === 'manual' && (
              <button
                type="button"
                onClick={() => {
                  setOfficeMode('auto');
                  // 自動判定モードに戻したとき、現在の住所で再判定を促すため resolveResult を維持
                  // (次の住所変更 or 再マウントで再トリガーされる)
                }}
                className="text-xs text-brand-primary underline"
              >
                自動判定に戻す
              </button>
            )}
          </Field>
        </div>

        {/* 詳細設定 — 通常は触らない例外用。既定は畳んでおく (設計 §1-1)。 */}
        <details className="rounded-md border border-border-default p-3">
          <summary
            className="cursor-pointer text-sm font-medium text-text-secondary"
            data-testid="patient-advanced-summary"
          >
            詳細設定
          </summary>
          <div className="mt-3">
            <Field
              label="カイポケ サービス内容の上書き"
              error={errors.kaipoke_service_content?.message}
              hint="空欄なら訪問看護区分と担当者の資格から自動で決まります"
            >
              <Input
                {...register('kaipoke_service_content')}
                data-testid="kaipoke-service-content-input"
                placeholder="例: 精神基本療養費Ⅲ・正看"
              />
            </Field>
          </div>
        </details>
      </Card>

      <Card className="p-5 space-y-4">
        <h2 className="font-serif text-lg font-bold text-text-primary">訪問条件</h2>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <Field label="性別制限" error={errors.sex_restriction?.message}>
            <SelectInput
              {...register('sex_restriction')}
              options={[
                ['', 'なし'],
                ...SEX_RESTRICTION_OPTIONS.map((v) => [v, SEX_RESTRICTION_LABEL[v]] as const),
              ]}
            />
          </Field>
          {/* Wave 18 Phase B-7: 2 名体制必須フラグ */}
          <Field
            label="複数スタッフでの訪問が必要"
            error={errors.requires_multiple_staff?.message}
            hint="2 名以上での訪問が必要な場合にチェック"
          >
            <Controller
              control={control}
              name="requires_multiple_staff"
              render={({ field }) => (
                <label
                  className="inline-flex items-center gap-2 text-sm text-text-secondary"
                  data-testid="requires-multiple-staff-label"
                >
                  <Checkbox
                    checked={!!field.value}
                    onCheckedChange={(c) => field.onChange(c === true)}
                    disabled={submitting}
                    aria-label="2 名以上での訪問が必要"
                    data-testid="requires-multiple-staff-checkbox"
                  />
                  2 名以上での訪問が必要
                </label>
              )}
            />
          </Field>
        </div>

        {/* 同住所紐付け / NGスタッフ も「訪問条件」の一部として同じ Card に収める
            (Phase G-21 / patient-ng-staff-design.md §8-1)。編集モード
            (patientId あり) のみ描画し、新規作成では保存後に設定してもらう。 */}
        {patientId ? (
          <>
            <SameAddressLinksSection patientId={patientId} embedded />
            <PatientNgStaffSection patientId={patientId} embedded />
          </>
        ) : null}
      </Card>

      <Card className="p-5 space-y-4">
        <h2 className="font-serif text-lg font-bold text-text-primary">希望訪問パターン</h2>
        <Controller
          control={control}
          name="weekly_pattern"
          render={({ field }) => (
            <WeeklyPatternEditor
              value={field.value}
              onChange={field.onChange}
              disabled={submitting}
              patientId={patientId}
            />
          )}
        />
        <Controller
          control={control}
          name="special_week"
          render={({ field }) => (
            <label className="inline-flex items-center gap-2 text-sm text-text-secondary">
              <Checkbox
                checked={!!field.value}
                onCheckedChange={(c) => field.onChange(c === true)}
              />
              特別週パターンを使用する (special_weekly_pattern)
            </label>
          )}
        />
      </Card>

      {/* 特別訪問週間 — 編集モード (既存患者) のみ。期間と週の目標を決めて
          カレンダーに ○ を足す上乗せ型の機能 (恒久パターンは触らない)。 */}
      {patientId ? (
        <Card className="p-5 space-y-3">
          <h2 className="font-serif text-lg font-bold text-text-primary">特別訪問週間</h2>
          <p className="text-sm text-text-secondary">
            退院直後など、一定期間だけ訪問を増やしたいときに使います。基本の固定訪問はそのままです。
          </p>
          <Button
            type="button"
            variant="outline"
            onClick={() => setSpecialWeekOpen(true)}
            disabled={submitting}
            data-testid="patient-form-special-visit-week-button"
          >
            特別訪問週間
          </Button>
        </Card>
      ) : null}

      <Card className="p-5 space-y-4">
        <h2 className="font-serif text-lg font-bold text-text-primary">備考</h2>
        <textarea
          {...register('note')}
          rows={4}
          className="w-full rounded-md border border-border-default bg-bg-base px-3 py-2 text-sm text-text-primary placeholder:text-text-muted focus-visible:outline-none focus-visible:border-brand-primary focus-visible:ring-2 focus-visible:ring-brand-primary-light"
        />
      </Card>

      <div className="flex items-center justify-end gap-2">
        <Button
          type="button"
          variant="outline"
          onClick={() => (onCancel ? onCancel() : window.history.back())}
          disabled={submitting}
        >
          キャンセル
        </Button>
        <Button type="submit" disabled={submitting}>
          {submitting ? '保存中…' : submitLabel}
        </Button>
      </div>

      {/* Radix Dialog は portal で body 直下に描かれるため、form の内側に置いても
          送信ボタン等と干渉しない。開いたときだけマウントする。 */}
      {patientId && specialWeekOpen ? (
        <SpecialVisitWeekDialog
          patientId={patientId}
          patientName={watchedName ?? ''}
          open
          onOpenChange={setSpecialWeekOpen}
        />
      ) : null}
    </form>
  );
}

interface SameAsInsurancePaneProps {
  address: string;
  lat: string;
  lng: string;
  /** 位置がいまの保険証の住所について決まっているか (PatientForm が求める)。 */
  status: 'ok' | 'loading' | 'notfound';
}

/**
 * 「保険証の住所と同じ」のときの訪問先 (入力はできない)。位置は PatientForm が
 * 保険証の住所から求めて lat/lng に入れる (サーバーは geocode しない)。
 * いまの住所について決まっていない位置は「住所から自動」と見せない。
 */
function SameAsInsurancePane({ address, lat, lng, status }: SameAsInsurancePaneProps) {
  const trimmed = address.trim();
  const mapUrl = googleMapsPlaceUrl(trimmed);
  const latNum = Number(lat);
  const lngNum = Number(lng);
  const position =
    status === 'ok' && lat !== '' && lng !== ''
      ? `位置 ${latNum.toFixed(4)}・${lngNum.toFixed(4)}（住所から自動）`
      : status === 'notfound'
        ? '位置が未確定（見つかりませんでした）'
        : '位置が未確定（調べています…）';

  return (
    <div
      className="flex flex-col gap-0.5 rounded-md border border-dashed border-border-default bg-bg-muted/40 px-3 py-2 text-sm"
      data-testid="visit-same-pane"
    >
      {trimmed ? (
        <>
          <span className="font-medium text-text-primary">{trimmed}</span>
          <span
            className={`text-xs ${status === 'notfound' ? 'text-warning-strong' : 'text-text-muted'}`}
            data-testid="visit-same-position"
          >
            {position}
            {mapUrl ? (
              <a
                href={mapUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="ml-3 text-brand-primary underline"
              >
                地図で見る
              </a>
            ) : null}
          </span>
        </>
      ) : (
        <span className="text-text-muted">（保険証の住所が空です。訪問先の位置は作れません）</span>
      )}
    </div>
  );
}

interface FieldProps {
  label: string;
  required?: boolean;
  error?: string;
  className?: string;
  hint?: string;
  children: React.ReactNode;
}

function Field({ label, required, error, className, hint, children }: FieldProps) {
  return (
    <label className={`flex flex-col gap-1 text-sm ${className ?? ''}`}>
      <span className="font-medium text-text-secondary">
        {label}
        {required ? <span className="ml-1 text-error">*</span> : null}
        {hint ? <span className="ml-2 text-xs font-normal text-text-muted">{hint}</span> : null}
      </span>
      {children}
      {error ? <span className="text-xs text-error">{error}</span> : null}
    </label>
  );
}

interface SelectInputProps extends React.SelectHTMLAttributes<HTMLSelectElement> {
  options: ReadonlyArray<readonly [string, string]>;
}

const SelectInput = React.forwardRef<HTMLSelectElement, SelectInputProps>(
  ({ options, className, ...props }, ref) => (
    <select
      ref={ref}
      className={`flex h-10 w-full rounded-md border border-border-default bg-bg-base px-3 py-2 text-sm text-text-primary focus-visible:outline-none focus-visible:border-brand-primary focus-visible:ring-2 focus-visible:ring-brand-primary-light ${className ?? ''}`}
      {...props}
    >
      {options.map(([value, label]) => (
        <option key={value} value={value}>
          {label}
        </option>
      ))}
    </select>
  ),
);
SelectInput.displayName = 'SelectInput';
