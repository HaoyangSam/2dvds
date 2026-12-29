import { Alert, Button, Card, Space, Tag, Typography } from 'antd';
import type { LeftNavItem } from '../../workspace/navConfig.ts';

interface Props {
  item: LeftNavItem;
  onOpenHomeFonts: () => void;
  onOpenHome: () => void;
}

export default function ModulePlaceholderPage({ item, onOpenHomeFonts, onOpenHome }: Props) {
  return (
    <Card>
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        <Space align="center" wrap>
          <Typography.Title level={3} style={{ margin: 0 }}>
            {item.label}
          </Typography.Title>
          <Tag color="orange" style={{ fontSize: 14, padding: '2px 10px' }} data-testid="placeholder-stage-tag">
            {item.stageLabel ?? `未实现 · 计划阶段 ${item.plannedStage ?? '后续'}`}
          </Tag>
        </Space>
        <Alert
          type="info"
          showIcon
          message="该模块尚未开始业务功能开发（诚实占位，不展示伪造功能或假按钮）"
          description={`${item.description} 软件底层数据 Schema、SQLite 事实源、时间/变换内核与撤销历史栈已为该模块预留统一接口。`}
        />
        <Space wrap>
          <Button type="primary" onClick={onOpenHome}>
            返回项目主页
          </Button>
          {item.key === 'library' || item.key === 'characters' ? (
            <Button onClick={onOpenHomeFonts}>前往项目字体管理（当前可用）</Button>
          ) : null}
        </Space>
      </Space>
    </Card>
  );
}
