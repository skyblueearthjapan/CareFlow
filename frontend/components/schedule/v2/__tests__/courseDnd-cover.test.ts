/**
 * 上に残す見出しに隠れたセルへ落とさない当たり判定 (2026-12-05)。
 * `excludeCoveredDroppables` は純粋関数なので、DOM を使わずに位置だけで確かめる。
 */
import { describe, expect, it, vi } from 'vitest';
import type { ClientRect, DroppableContainer } from '@dnd-kit/core';

import {
  coverAwareCollisionDetection,
  excludeCoveredDroppables,
  type DndCover,
} from '../courseDnd';
import { DND_COVER_ATTR } from '@/components/ui/synced-h-scroll';

function rect(left: number, top: number, width: number, height: number): ClientRect {
  return { left, top, width, height, right: left + width, bottom: top + height };
}

function container(id: string, node: HTMLElement | null): DroppableContainer {
  return {
    id,
    key: id,
    data: { current: {} },
    disabled: false,
    node: { current: node },
    rect: { current: null },
  };
}

// 本体のセル (見出しの下を流れる) と、盤面の外の droppable (プールなど)。
const inBoard = document.createElement('td');
const outside = document.createElement('div');

// 見出しは画面の y=100〜140、x=0〜800 に張り付いている。
const cover: DndCover = {
  rect: rect(0, 100, 800, 40),
  owns: (node) => node === inBoard,
};

describe('excludeCoveredDroppables', () => {
  it('見出しの下に全部もぐったセルは外す', () => {
    const containers = [container('sw-cell:a:0', inBoard)];
    const rects = new Map([['sw-cell:a:0', rect(0, 60, 176, 70)]]); // 60〜130 → 見出しの下端 140 より上
    const out = excludeCoveredDroppables(containers, rects, [cover], { x: 50, y: 300 });
    expect(out.containers).toHaveLength(0);
    expect(out.rects.has('sw-cell:a:0')).toBe(false);
  });

  it('半分もぐったセルは見えている部分 (見出しの下端より下) に切り詰める', () => {
    const containers = [container('sw-cell:a:0', inBoard)];
    const rects = new Map([['sw-cell:a:0', rect(10, 120, 176, 80)]]); // 120〜200
    const out = excludeCoveredDroppables(containers, rects, [cover], { x: 50, y: 300 });
    expect(out.containers.map((c) => c.id)).toEqual(['sw-cell:a:0']);
    expect(out.rects.get('sw-cell:a:0')).toEqual({
      left: 10,
      right: 186,
      width: 176,
      top: 140,
      bottom: 200,
      height: 60,
    });
  });

  it('ポインタが見出しの上にあるときは、本体のどのセルにも落とさない', () => {
    const containers = [container('sw-cell:a:0', inBoard), container('pool', outside)];
    const rects = new Map([
      ['sw-cell:a:0', rect(0, 150, 176, 80)], // 見えているセルでも
      ['pool', rect(820, 0, 300, 600)],
    ]);
    const out = excludeCoveredDroppables(containers, rects, [cover], { x: 50, y: 120 });
    expect(out.containers.map((c) => c.id)).toEqual(['pool']);
  });

  it('横にはみ出した (横スクロールで隠れた) 部分も切り詰め、全部外なら外す', () => {
    const containers = [container('sw-cell:a:5', inBoard), container('sw-cell:a:6', inBoard)];
    const rects = new Map([
      ['sw-cell:a:5', rect(700, 200, 176, 80)], // 700〜876 → 800 まで
      ['sw-cell:a:6', rect(876, 200, 176, 80)], // 全部右の外
    ]);
    const out = excludeCoveredDroppables(containers, rects, [cover], null);
    expect(out.containers.map((c) => c.id)).toEqual(['sw-cell:a:5']);
    expect(out.rects.get('sw-cell:a:5')).toMatchObject({ left: 700, right: 800, width: 100 });
  });

  it('見出しの下に入っていないセルと、盤面の外の droppable はそのまま', () => {
    const containers = [container('sw-cell:a:0', inBoard), container('pool', outside)];
    const cellRect = rect(0, 150, 176, 80);
    const poolRect = rect(820, 0, 300, 600); // 見出しより上・右にあっても本体ではない
    const rects = new Map([
      ['sw-cell:a:0', cellRect],
      ['pool', poolRect],
    ]);
    const out = excludeCoveredDroppables(containers, rects, [cover], { x: 900, y: 120 });
    expect(out.containers.map((c) => c.id)).toEqual(['sw-cell:a:0', 'pool']);
    expect(out.rects.get('sw-cell:a:0')).toBe(cellRect);
    expect(out.rects.get('pool')).toBe(poolRect);
  });

  it('見出しが無いときは何も変えない', () => {
    const containers = [container('sw-cell:a:0', inBoard)];
    const rects = new Map([['sw-cell:a:0', rect(0, 60, 176, 70)]]);
    const out = excludeCoveredDroppables(containers, rects, [], { x: 50, y: 120 });
    expect(out.containers).toBe(containers);
    expect(out.rects).toBe(rects);
  });
});

describe('coverAwareCollisionDetection (盤面の DndContext の当たり判定)', () => {
  function setup() {
    // SyncedHScroll と同じ形: 外の箱 > [見出しの箱 (印つき), 本体 > セル]
    const root = document.createElement('div');
    const head = document.createElement('div');
    head.setAttribute(DND_COVER_ATTR, 'true');
    head.getBoundingClientRect = () => rect(0, 100, 800, 40) as DOMRect;
    const body = document.createElement('div');
    const cell = document.createElement('td');
    body.appendChild(cell);
    root.append(head, body);
    document.body.appendChild(root);
    return { root, cell };
  }

  function args(
    cellRect: ClientRect,
    collisionRect: ClientRect,
    pointer: { x: number; y: number },
  ) {
    const c = container('sw-cell:a:0', null);
    return {
      active: {
        id: 'pool-patient:p1',
        data: { current: {} },
        rect: { current: { initial: null, translated: null } },
      },
      collisionRect,
      droppableRects: new Map([['sw-cell:a:0', cellRect]]),
      droppableContainers: [c],
      pointerCoordinates: pointer,
      c,
    };
  }

  it('見出しの上で離すと、下に隠れたセルに当たらない', () => {
    const { root, cell } = setup();
    try {
      const a = args(rect(0, 90, 176, 80), rect(20, 95, 120, 40), { x: 60, y: 120 });
      a.c.node.current = cell;
      expect(coverAwareCollisionDetection(a as never)).toEqual([]);
    } finally {
      root.remove();
    }
  });

  it('見えているセルの上で離すと、今までどおり当たる', () => {
    const { root, cell } = setup();
    try {
      const a = args(rect(0, 150, 176, 80), rect(20, 160, 120, 40), { x: 60, y: 180 });
      a.c.node.current = cell;
      expect(coverAwareCollisionDetection(a as never).map((x) => x.id)).toEqual(['sw-cell:a:0']);
    } finally {
      root.remove();
    }
  });

  it('見出しが画面に無いときは既定の当たり判定のまま', () => {
    const a = args(rect(0, 90, 176, 80), rect(20, 95, 120, 40), { x: 60, y: 120 });
    a.c.node.current = document.createElement('td');
    expect(coverAwareCollisionDetection(a as never).map((x) => x.id)).toEqual(['sw-cell:a:0']);
  });

  it('見出しの箱は 1 フレームに 1 回だけ探して測り、次のフレームで読み直す', async () => {
    // 前の試験の読み取りが残らないよう、1 フレーム待つ。
    await new Promise((r) => requestAnimationFrame(() => r(null)));
    const { root, cell } = setup();
    const head = root.firstElementChild as HTMLElement;
    const measure = vi.fn(() => rect(0, 100, 800, 40) as DOMRect);
    head.getBoundingClientRect = measure;
    const qsa = vi.spyOn(document, 'querySelectorAll');
    try {
      const a = args(rect(0, 90, 176, 80), rect(20, 95, 120, 40), { x: 60, y: 120 });
      a.c.node.current = cell;
      expect(coverAwareCollisionDetection(a as never)).toEqual([]);
      expect(coverAwareCollisionDetection(a as never)).toEqual([]);
      expect(qsa).toHaveBeenCalledTimes(1);
      expect(measure).toHaveBeenCalledTimes(1);
      await new Promise((r) => requestAnimationFrame(() => r(null)));
      // 次のフレームでは新しい位置を読む (見出しが下へ動いた = セルは見えている)。
      measure.mockImplementation(() => rect(0, 0, 800, 40) as DOMRect);
      expect(coverAwareCollisionDetection(a as never).map((x) => x.id)).toEqual(['sw-cell:a:0']);
      expect(measure).toHaveBeenCalledTimes(2);
    } finally {
      qsa.mockRestore();
      root.remove();
    }
  });

  it('同じフレームでも見出しの箱が外れたら読み直す', async () => {
    await new Promise((r) => requestAnimationFrame(() => r(null)));
    const first = setup();
    const a = args(rect(0, 90, 176, 80), rect(20, 95, 120, 40), { x: 60, y: 120 });
    a.c.node.current = first.cell;
    expect(coverAwareCollisionDetection(a as never)).toEqual([]);
    first.root.remove();
    // 見出しが無くなった = 既定の当たり判定に戻る。
    expect(coverAwareCollisionDetection(a as never).map((x) => x.id)).toEqual(['sw-cell:a:0']);
  });
});
