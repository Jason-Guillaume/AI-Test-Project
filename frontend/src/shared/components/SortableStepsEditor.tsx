/**
 * 可拖拽排序测试步骤编辑器（基于 @dnd-kit/core + @dnd-kit/sortable）。
 */
import { DeleteOutlined, HolderOutlined, PlusOutlined } from '@ant-design/icons';
import {
  DndContext,
  KeyboardSensor,
  PointerSensor,
  closestCenter,
  useSensor,
  useSensors,
  type DragEndEvent,
} from '@dnd-kit/core';
import {
  SortableContext,
  arrayMove,
  sortableKeyboardCoordinates,
  useSortable,
  verticalListSortingStrategy,
} from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import { Button, Input, Space } from 'antd';

export interface EditableTestStep {
  uid: string;
  action: string;
  expected: string;
  data_ref?: string;
  original?: Record<string, unknown>;
}

function SortableStepRow({
  step,
  index,
  onChange,
  onRemove,
}: {
  step: EditableTestStep;
  index: number;
  onChange: (uid: string, patch: Partial<EditableTestStep>) => void;
  onRemove: (uid: string) => void;
}) {
  const { attributes, listeners, setNodeRef, transform, transition } = useSortable({ id: step.uid });

  return (
    <div
      ref={setNodeRef}
      style={{
        transform: CSS.Transform.toString(transform),
        transition,
        display: 'grid',
        gridTemplateColumns: '28px 1fr 1fr 120px 32px',
        gap: 8,
        alignItems: 'center',
        padding: '6px 8px',
        border: '1px solid var(--atp-border)',
        borderRadius: 6,
        background: 'var(--atp-surface)',
      }}
    >
      <span
        {...attributes}
        {...listeners}
        role="button"
        tabIndex={0}
        aria-label={`拖拽或键盘调整第 ${index + 1} 步顺序`}
        title="拖拽或按空格+方向键调整步骤顺序"
        style={{ cursor: 'grab', color: 'var(--atp-muted)', display: 'flex', alignItems: 'center', gap: 2 }}
      >
        <HolderOutlined />
        <span style={{ fontSize: 11 }}>{index + 1}</span>
      </span>
      <Input
        size="small"
        placeholder="操作步骤（如：调用登录接口）"
        value={step.action}
        onChange={(e) => onChange(step.uid, { action: e.target.value })}
      />
      <Input
        size="small"
        placeholder="预期结果（如：返回 200 且含 token）"
        value={step.expected}
        onChange={(e) => onChange(step.uid, { expected: e.target.value })}
      />
      <Input
        size="small"
        placeholder="数据引用 ${data.*}"
        value={step.data_ref ?? ''}
        onChange={(e) => onChange(step.uid, { data_ref: e.target.value })}
      />
      <Button
        size="small"
        type="text"
        danger
        aria-label={`删除第 ${index + 1} 步`}
        icon={<DeleteOutlined />}
        onClick={() => onRemove(step.uid)}
      />
    </div>
  );
}

export function SortableStepsEditor({
  steps,
  onChange,
}: {
  steps: EditableTestStep[];
  onChange: (next: EditableTestStep[]) => void;
}) {
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 4 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );

  const handleDragEnd = (event: DragEndEvent) => {
    const { active, over } = event;
    if (!over || active.id === over.id) return;
    const oldIndex = steps.findIndex((s) => s.uid === active.id);
    const newIndex = steps.findIndex((s) => s.uid === over.id);
    if (oldIndex >= 0 && newIndex >= 0) {
      onChange(arrayMove(steps, oldIndex, newIndex));
    }
  };

  const handleAdd = () => {
    onChange([
      ...steps,
      { uid: `step-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`, action: '', expected: '' },
    ]);
  };

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={8}>
      <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={handleDragEnd}>
        <SortableContext items={steps.map((s) => s.uid)} strategy={verticalListSortingStrategy}>
          {steps.map((step, idx) => (
            <SortableStepRow
              key={step.uid}
              step={step}
              index={idx}
              onChange={(uid, patch) =>
                onChange(steps.map((item) => (item.uid === uid ? { ...item, ...patch } : item)))
              }
              onRemove={(uid) => onChange(steps.filter((item) => item.uid !== uid))}
            />
          ))}
        </SortableContext>
      </DndContext>
      <Button size="small" type="dashed" block icon={<PlusOutlined />} onClick={handleAdd}>
        新增测试步骤（支持拖拽排序）
      </Button>
    </Space>
  );
}
