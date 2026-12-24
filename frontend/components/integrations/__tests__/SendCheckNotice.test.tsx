/**
 * SendCheckNotice — カイポケへ送る前の確認
 * (kaipoke-send-required-fields-design-2026-12-24 §C)。
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';

vi.mock('@/lib/queries/monthSend', () => ({ useMonthStatus: () => ({ data: undefined }) }));

import { SendCheckNotice } from '../SendCheckNotice';

function entry(over: Record<string, unknown> = {}) {
  return {
    code: 'staff_qualification_missing',
    subject_type: 'staff',
    subject_id: 'staff-1',
    name: '職員A',
    count: 3,
    message: '職員Aさん：資格が未登録です（3 件）',
    ...over,
  };
}

describe('SendCheckNotice', () => {
  it.each([[undefined], [null], [{}], [{ blocked: [], notices: [] }]])(
    '抜けが無い・send_check が無いなら何も出さない (%j)',
    (check) => {
      const { container } = render(<SendCheckNotice check={check} />);
      expect(container).toBeEmptyDOMElement();
    },
  );

  it('送れない予定は、件数・理由・登録を開くリンクを出す', () => {
    render(
      <SendCheckNotice
        blockedCount={4}
        check={{
          blocked: [
            entry(),
            entry({
              code: 'patient_insurance_missing',
              subject_type: 'patient',
              subject_id: 'patient-1',
              message: '利用者B様：保険が未登録です（1 件）',
            }),
            entry({
              code: 'visit_time_invalid',
              subject_type: 'visit',
              subject_id: 'visit-1',
              message: '利用者C様：開始と終了の時刻が逆です',
            }),
          ],
          notices: [],
        }}
      />,
    );
    const box = screen.getByTestId('send-check-blocked');
    expect(box).toHaveTextContent('送れない予定が 4 件あります');
    expect(box).toHaveTextContent('職員Aさん：資格が未登録です（3 件）');
    expect(within(box).getByRole('link', { name: '職員の登録を開く' })).toHaveAttribute(
      'href',
      '/staff/staff-1/edit',
    );
    expect(within(box).getByRole('link', { name: '患者の登録を開く' })).toHaveAttribute(
      'href',
      '/patients/patient-1/edit',
    );
    // 予定そのものの理由には、開く登録が無い。
    expect(within(box).getAllByRole('link')).toHaveLength(2);
    expect(screen.queryByTestId('send-check-notices')).toBeNull();
  });

  it('注意は、カイポケの登録の確かめとほかを分けて出す', () => {
    render(
      <SendCheckNotice
        check={{
          blocked: [],
          notices: [
            entry({ code: 'staff_not_seen_in_kaipoke', message: '職員Aさん（2 件）' }),
            entry({ code: 'companion_overflow', message: '同行者が 3 人目より後にいます' }),
          ],
        }}
      />,
    );
    expect(screen.queryByTestId('send-check-blocked')).toBeNull();
    expect(screen.getByTestId('send-check-not-seen')).toHaveTextContent(
      'カイポケに登録があるか確かめてください',
    );
    expect(screen.getByTestId('send-check-notices')).toHaveTextContent('同行者が 3 人目より後');
  });

  it('カイポケの職種が空の注意には、らく助の登録のリンクを出さない', () => {
    render(
      <SendCheckNotice
        check={{
          blocked: [],
          notices: [entry({ code: 'kaipoke_job_blank', message: '職種が空' })],
        }}
      />,
    );
    expect(screen.getByTestId('send-check-notices')).toHaveTextContent('職種が空');
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('多い一覧は折りたたむ', () => {
    render(
      <SendCheckNotice
        check={{
          blocked: Array.from({ length: 6 }, (_, i) => entry({ subject_id: `s-${i}` })),
          notices: [],
        }}
      />,
    );
    expect(screen.getByText('一覧を見る（6 行）').closest('details')).not.toHaveAttribute('open');
  });
});
