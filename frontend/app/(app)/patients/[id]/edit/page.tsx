/**
 * Patient edit (Phase 3-4).
 *
 * Loads via usePatient(id), submits via useUpdatePatient(id) -> PATCH.
 * Role gate: admin/manager only.
 *
 * W10-FE3: EditPageStickyBar を追加し、未保存変更を画面下部で通知する。
 * 連絡先 (管理者だけ・contacts-phone-email-design-2026-11-05 §7): 患者の保存が成功した後に
 * PUT。連絡先だけ失敗したら誤りを出して入力を残す (画面は移らない)。
 */
'use client';

import Link from 'next/link';
import { useParams, useRouter } from 'next/navigation';
import { useCallback, useMemo, useRef, useState } from 'react';
import { useSession } from 'next-auth/react';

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
import { Skeleton } from '@/components/ui/skeleton';
import { toast } from '@/components/ui/sonner';
import { EditPageStickyBar } from '@/components/EditPageStickyBar';
import { RecordNavigator, type NavigatorRecord } from '@/components/RecordNavigator';
import { PatientStatusChangeDialog } from '@/components/patients/PatientStatusChangeDialog';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import { usePatientStatusGate } from '@/lib/hooks/usePatientStatusGate';
import {
  useDeletePatient,
  usePatient,
  usePatients,
  useUpdatePatient,
} from '@/lib/queries/patients';
import {
  patientReadToFormValues,
  type PatientFormValues,
  type WeeklyPattern,
} from '@/lib/schemas/patient';

import { PatientForm, type PatientFormHandle } from '../../_components/PatientForm';
import { PatientFixedVisitsPanel } from '../../_components/PatientFixedVisitsPanel';
import { usePatientContactsEditor } from '@/components/patients/usePatientContactsEditor';
import { isAdminRole } from '@/lib/rbac';

export default function EditPatientPage() {
  const params = useParams<{ id: string }>();
  const id = params?.id ?? '';
  const router = useRouter();
  const { data: session, status } = useSession();
  const role = session?.user?.role;
  const canEdit = isAdminRole(role);
  const canDelete = role === 'admin';

  const { data: patient, isLoading, isError, error } = usePatient(id);
  const { data: patientsList } = usePatients({ limit: 500 });
  const navRecords = useMemo<NavigatorRecord[]>(
    () =>
      (patientsList?.items ?? []).map((p) => ({
        id: p.id,
        code: p.code,
        name: p.name,
        kana: p.kana,
      })),
    [patientsList],
  );
  const initialFormValues = useMemo(
    () => (patient ? patientReadToFormValues(patient) : undefined),
    [patient],
  );
  const updateMutation = useUpdatePatient(id, initialFormValues);
  const deleteMutation = useDeletePatient();
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);

  // sticky bar 用: フォームの isDirty 状態と外部操作ハンドル
  const [isFormDirty, setIsFormDirty] = useState(false);
  const contacts = usePatientContactsEditor({ patientId: id, enabled: canEdit });
  const anyDirty = isFormDirty || contacts.dirty;
  // 訪問頻度: フォームの保存前の頻度 (固定訪問の枠の欄の注意書き用)。
  const [formVisitFrequency, setFormVisitFrequency] = useState<string | null | undefined>(
    undefined,
  );
  const formHandleRef = useRef<PatientFormHandle>(null);

  const handleBeforeNavigate = useCallback(() => {
    if (!anyDirty) return true;
    return window.confirm(
      '未保存の変更があります。移動するとこれらの変更は失われます。続行しますか？',
    );
  }, [anyDirty]);

  const handleDelete = async () => {
    try {
      await deleteMutation.mutateAsync(id);
      toast.success('患者を削除しました');
      router.push('/patients');
    } catch (e) {
      toast.error(`削除に失敗しました: ${e instanceof Error ? e.message : '不明なエラー'}`);
    }
  };

  // ステータス変更 (稼働中 ⇄ 非稼働) は保存前に確認ダイアログを挟み、
  // status-change API (予定の取消 / 型からの再生成) を先に走らせる。
  const statusGate = usePatientStatusGate({
    patientId: id,
    patientName: patient?.name ?? '',
    initialStatus: patient?.status as string | null | undefined,
    saveFieldsFirst: {
      initial: initialFormValues,
      save: (values) => updateMutation.mutateAsync({ ...values, __omitStatus: true }),
    },
  });

  const handleSubmit = useMemo(() => {
    const gated = statusGate.wrapSubmit(async (values: PatientFormValues, { omitStatus }) => {
      setErrorMessage(null);
      try {
        await updateMutation.mutateAsync(omitStatus ? { ...values, __omitStatus: true } : values);
        toast.success('患者情報を更新しました');
      } catch (e) {
        const msg = apiErrorMessage(e, '不明なエラー');
        setErrorMessage(msg);
        toast.error(`更新に失敗しました: ${msg}`);
        return;
      }
      // 連絡先は患者の保存の後。失敗したら画面に残す (入力を消さない)。
      if (await contacts.saveTo(id)) router.push(`/patients/${id}`);
    });
    return async (values: PatientFormValues) => {
      // 形の違う電話・メールは、患者の保存より先に止める (片方だけ保存しない)。
      if (!contacts.validate()) {
        toast.error('連絡先の電話番号・メールアドレスを確かめてください');
        return;
      }
      await gated(values);
    };
  }, [statusGate, updateMutation, router, id, contacts]);

  const retryContacts = async () => {
    if (contacts.validate() && (await contacts.saveTo(id))) router.push(`/patients/${id}`);
  };

  if (status === 'loading' || isLoading) {
    return (
      <section className="space-y-4">
        <Skeleton className="h-8 w-1/3" />
        <Skeleton className="h-64 w-full" />
      </section>
    );
  }

  if (!canEdit) {
    return (
      <Alert variant="destructive">
        <AlertTitle>権限がありません</AlertTitle>
        <AlertDescription>患者の編集は管理者またはマネージャーのみ実行できます。</AlertDescription>
      </Alert>
    );
  }

  if (isError || !patient) {
    return (
      <Alert variant="destructive">
        <AlertTitle>取得に失敗しました</AlertTitle>
        <AlertDescription>
          {error instanceof Error ? error.message : '患者情報を読み込めませんでした'}
        </AlertDescription>
      </Alert>
    );
  }

  const defaults = initialFormValues ?? patientReadToFormValues(patient);

  return (
    <section className="space-y-4">
      {/* grid 3 列 (1fr - auto - 1fr) で RecordNavigator を viewport 中央に固定. */}
      <header className="grid grid-cols-1 items-end gap-3 lg:grid-cols-[1fr_auto_1fr]">
        <div>
          <p className="text-sm text-text-muted">
            <Link href={`/patients/${id}`} className="hover:underline">
              ← 患者詳細へ
            </Link>
          </p>
          <h1 className="font-serif text-2xl font-bold text-text-primary">
            患者編集
            <span className="ml-2 text-base font-normal text-text-secondary">
              {patient.name} ({patient.code})
            </span>
          </h1>
        </div>
        <div className="flex justify-center">
          {navRecords.length > 0 && (
            <RecordNavigator
              currentId={id}
              records={navRecords}
              hrefTemplate="/patients/{id}/edit"
              entityLabel="患者"
              onBeforeNavigate={handleBeforeNavigate}
            />
          )}
        </div>
        <div className="flex gap-2 lg:justify-end">
          {canDelete && !patient.deleted_at ? (
            <Button
              variant="destructive"
              onClick={() => setDeleteConfirmOpen(true)}
              disabled={deleteMutation.isPending}
            >
              削除
            </Button>
          ) : null}
        </div>
      </header>

      <PatientForm
        defaultValues={defaults}
        onSubmit={handleSubmit}
        onCancel={() => router.push(`/patients/${id}`)}
        submitting={updateMutation.isPending}
        errorMessage={errorMessage}
        submitLabel="更新"
        onDirtyChange={setIsFormDirty}
        formRef={formHandleRef}
        patientId={id}
        onVisitFrequencyChange={setFormVisitFrequency}
        contacts={
          contacts.enabled && contacts.loaded
            ? {
                value: contacts.drafts,
                onChange: contacts.setDrafts,
                errorMessage: contacts.error,
                onRetry: contacts.failed ? () => void retryContacts() : undefined,
                retrying: contacts.saving,
              }
            : undefined
        }
      />
      {contacts.enabled && contacts.loadError ? (
        <Alert variant="destructive">
          <AlertTitle>連絡先を読み込めませんでした</AlertTitle>
          <AlertDescription>
            画面を開き直してください。連絡先はこのまま保存しても変わりません。
          </AlertDescription>
        </Alert>
      ) : null}

      <PatientFixedVisitsPanel
        patientId={id}
        weeklyPattern={patient.weekly_pattern as WeeklyPattern | null | undefined}
        primaryOfficeId={patient.primary_office_id}
        requiresMultipleStaff={patient.requires_multiple_staff === true}
        patientStatus={patient.status}
        pendingVisitFrequency={formVisitFrequency}
      />

      <PatientStatusChangeDialog {...statusGate.dialogProps} />

      <EditPageStickyBar
        isDirty={anyDirty}
        isSaving={updateMutation.isPending || contacts.saving}
        errorMessage={errorMessage ?? undefined}
        onDiscard={() => {
          formHandleRef.current?.resetForm();
          contacts.reset();
        }}
        onSave={() => formHandleRef.current?.submitForm()}
      />

      <Dialog open={deleteConfirmOpen} onOpenChange={setDeleteConfirmOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>患者を削除しますか？</DialogTitle>
            <DialogDescription>
              以下の患者を削除します（ソフト削除）。この操作は取り消せます（管理者復旧）。
            </DialogDescription>
          </DialogHeader>
          <p className="rounded-md border border-border-default bg-bg-muted/50 px-3 py-2 text-sm">
            <span className="font-medium">{patient.name}</span>
            <span className="ml-2 text-text-muted tnum">({patient.code})</span>
          </p>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setDeleteConfirmOpen(false)}
              disabled={deleteMutation.isPending}
            >
              キャンセル
            </Button>
            <Button
              variant="destructive"
              onClick={() => {
                setDeleteConfirmOpen(false);
                void handleDelete();
              }}
              disabled={deleteMutation.isPending}
            >
              {deleteMutation.isPending ? '削除中…' : '削除'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}
