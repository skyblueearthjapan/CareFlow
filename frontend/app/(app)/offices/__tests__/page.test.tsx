/**
 * /offices — 探す欄はかなの違いを気にせず、拠点名・コード・住所に当てる
 * (search-ui-unify-design-2026-12-05 §2-2・レビュー M-3)。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';

const { useOfficesMock } = vi.hoisted(() => ({ useOfficesMock: vi.fn() }));

vi.mock('@/lib/queries/offices', () => ({ useOffices: useOfficesMock }));

import OfficesPage from '../page';

const OFFICES = [
  { id: 'o1', code: 'EAST', name: 'ひがし拠点', address: '東京都足立区', operating_weekdays: [] },
  {
    id: 'o2',
    code: 'WEST',
    name: '西ステーション',
    address: '東京都杉並区',
    operating_weekdays: [],
  },
];

beforeEach(() => {
  vi.useFakeTimers();
  useOfficesMock.mockReturnValue({
    offices: OFFICES,
    isLoading: false,
    isError: false,
    error: null,
  });
});

afterEach(() => {
  vi.useRealTimers();
  useOfficesMock.mockReset();
});

function search(text: string) {
  fireEvent.change(screen.getByLabelText('検索'), { target: { value: text } });
  act(() => {
    vi.advanceTimersByTime(350);
  });
}

describe('OfficesPage — 探す欄', () => {
  it('一覧は 1 回で読み、探す文字はサーバーへ送らない', () => {
    render(<OfficesPage />);
    search('ヒガシ');
    for (const [params] of useOfficesMock.mock.calls) {
      expect(params).toEqual({ limit: 2000 });
    }
  });

  it('上限まで読めたときだけ「最初の N 件の中から探しています」を出す', () => {
    const { unmount } = render(<OfficesPage />);
    expect(screen.queryByTestId('offices-search-capped')).not.toBeInTheDocument();
    unmount();

    const many = Array.from({ length: 2000 }, (_, i) => ({
      id: `m${i}`,
      code: `C${i}`,
      name: `拠点${i}`,
      address: null,
      operating_weekdays: [],
    }));
    useOfficesMock.mockReturnValue({
      offices: many,
      isLoading: false,
      isError: false,
      error: null,
    });
    render(<OfficesPage />);
    expect(screen.getByTestId('offices-search-capped')).toHaveTextContent(
      '最初の 2000 件の中から探しています',
    );
  });

  it('カタカナでひらがなの拠点名に当たる', () => {
    render(<OfficesPage />);
    search('ヒガシ');
    expect(screen.getByText('ひがし拠点')).toBeInTheDocument();
    expect(screen.queryByText('西ステーション')).not.toBeInTheDocument();
  });

  it('住所・コード (大文字・小文字を問わず・全角でも) に当たる', () => {
    render(<OfficesPage />);
    search('杉並');
    expect(screen.getByText('西ステーション')).toBeInTheDocument();
    expect(screen.queryByText('ひがし拠点')).not.toBeInTheDocument();

    search('ｅａｓｔ');
    expect(screen.getByText('ひがし拠点')).toBeInTheDocument();
    expect(screen.queryByText('西ステーション')).not.toBeInTheDocument();
  });
});
