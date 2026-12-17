"use client";

import { CapabilityCard } from "@/lib/types";
import CapabilityCardComponent from "@/components/common/CapabilityCard";

const CARDS: CapabilityCard[] = [
  {
    icon: "📊",
    title: "市场与竞品",
    description: "对比竞品价格、评分、卖点和历史快照",
    prompt: "基于示例数据分析 Amazon 德国站女士手表市场，对比三款竞品",
  },
  {
    icon: "🛒",
    title: "多语言 Listing",
    description: "生成站点文案，自动校验后提交人工审核",
    prompt: "分析 Amazon 德国站女士手表的三款示例竞品、关键词和评论，为 WATCH-33 生成完整德语 Listing",
  },
  {
    icon: "📦",
    title: "关键词挖掘",
    description: "查看核心词、长尾词、搜索量和竞争度",
    prompt: "挖掘 Amazon 英国站女士手表的核心关键词和长尾词",
  },
  {
    icon: "🔍",
    title: "产品知识",
    description: "检索说明与规格，追溯答案出处",
    prompt: "根据德国站知识库，WATCH-33 的表带能更换吗？请给出资料引用。",
  },
];

interface Props {
  onPromptClick: (prompt: string) => void;
}

export default function WelcomeScreen({ onPromptClick }: Props) {
  return (
    <div className="flex-1 flex flex-col items-center justify-center px-8">
      <div className="max-w-2xl w-full text-center">
        {/* 标题 */}
        <h1 className="text-2xl font-bold text-gray-900 mb-2">
          跨境电商智能运营
        </h1>
        <p className="text-sm text-gray-500 mb-8">
          女士手表市场调研、产品知识与多语言 Listing
        </p>

        {/* 功能卡片 2x2 */}
        <div className="grid grid-cols-2 gap-4">
          {CARDS.map((card) => (
            <CapabilityCardComponent
              key={card.title}
              card={card}
              onClick={onPromptClick}
            />
          ))}
        </div>
      </div>
    </div>
  );
}
