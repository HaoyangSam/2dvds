/** 与后端对齐的前端核心类型定义。 */
export interface GeometrySize {
  base_width: number;
  base_height: number;
}

export interface Transform2D {
  x: number;
  y: number;
  scale_x: number;
  scale_y: number;
  rotation: number;
  anchor_x: number;
  anchor_y: number;
  lock_aspect_ratio: boolean;
}

export interface LayerState {
  layer_order: number;
  visible: boolean;
  locked: boolean;
}

export interface DisplaySize {
  display_width: number;
  display_height: number;
}

/** 与后端 schemas/geometry.py 的 Affine2D JSON 形态一致。 */
export interface Affine2D {
  a: number;
  b: number;
  c: number;
  d: number;
  e: number;
  f: number;
}

export interface HierarchyNode {
  id: string;
  parent_id: string | null;
  transform: Transform2D;
  geometry: GeometrySize;
  layer_order: number;
}

export interface MicrosecondSpan {
  mode: 'microsecond';
  start_us: number;
  duration_us: number;
}

export interface FrameSpan {
  mode: 'frame';
  start_frame: number;
  duration_frames: number;
}

export type TimeSpan = MicrosecondSpan | FrameSpan;

export interface SampleSpan {
  sample_start: number;
  sample_count: number;
  sample_rate: number;
}

export interface RationalValue {
  numerator: number;
  denominator: number;
}

export interface TimelineOverlapItem {
  event_id: string;
  target_instance_id: string;
  channel: string;
  span: TimeSpan;
  allow_overlap: boolean;
  priority: number;
}

export interface OverlapConflict {
  target_instance_id: string;
  channel: string;
  event_a_id: string;
  event_b_id: string;
  overlap_start_us: RationalValue;
  overlap_end_us: RationalValue;
  warning_only: boolean;
}
