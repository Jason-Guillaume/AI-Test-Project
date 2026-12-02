import { Select, Space, Typography } from 'antd';
import type { TaskModelRole } from '../api/superagentTypes';

const ROLES: Array<{ key: TaskModelRole; label: string }> = [
  { key: 'supervisor', label: '协调模型' },
  { key: 'planner', label: '规划模型' },
  { key: 'worker', label: '执行模型' },
  { key: 'reviewer', label: '复审模型' },
];

interface TaskRoleModelsProps {
  roles: Partial<Record<TaskModelRole, number>>;
  onChange: (roles: Partial<Record<TaskModelRole, number>>) => void;
  options: Array<{ value: number; label: string }>;
  loading: boolean;
}

export function TaskRoleModels({ roles, onChange, options, loading }: TaskRoleModelsProps) {
  return (
    <Space wrap size={12} className="atp-full-width">
      {ROLES.map(({ key, label }) => (
        <Space direction="vertical" size={4} key={key}>
          <Typography.Text type="secondary">{label}</Typography.Text>
          <Select<number>
            aria-label={label} size="small" allowClear placeholder="沿用团队策略"
            style={{ width: 180 }} loading={loading} options={options} value={roles[key]}
            onChange={(value) => onChange({ ...roles, [key]: value })}
          />
        </Space>
      ))}
    </Space>
  );
}
