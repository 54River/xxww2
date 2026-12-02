<script setup>
import { useDashboardStore } from '../../../stores/dashboard'

const dashboardStore = useDashboardStore()
</script>

<template>
  <div>
    <h3 class="section-title">版本信息</h3>

    <!-- 项目地址 -->
    <div class="project-link-container">
      <a href="https://github.com/wyeeeee/hajimi" target="_blank" rel="noopener noreferrer" class="project-link">
        <span class="github-icon">🌸</span>
        <span class="project-text">项目地址：github.com/wyeeeee/hajimi</span>
        <span class="github-icon">🌸</span>
      </a>
    </div>
  </div>
</template>

<style scoped>
.section-title {
  color: var(--color-heading);
  border-bottom: 1px solid var(--color-border);
  padding-bottom: 10px;
  margin-bottom: 20px;
  transition: all 0.3s ease;
  position: relative;
  font-weight: 600;
}

.section-title::after {
  content: '';
  position: absolute;
  bottom: -1px;
  left: 0;
  width: 50px;
  height: 2px;
  background: var(--gradient-primary);
}

/* 项目链接样式 */
.project-link-container {
  display: flex;
  justify-content: center;
  align-items: center;
  padding: 12px 15px;
  margin-top: 8px;
  transition: all 0.3s ease;
}

.project-link {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--button-primary);
  text-decoration: none;
  font-size: 14px;
  padding: 10px 18px;
  border-radius: var(--radius-full);
  background-color: var(--stats-item-bg);
  transition: all 0.3s ease;
  box-shadow: var(--shadow-sm);
  border: 1px solid var(--card-border);
  position: relative;
  overflow: hidden;
}

.project-link::before {
  content: '';
  position: absolute;
  top: 0;
  left: 0;
  width: 100%;
  height: 100%;
  background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.1), transparent);
  transform: translateX(-100%);
  transition: transform 0.6s ease;
}

.project-link:hover {
  transform: translateY(-3px);
  box-shadow: var(--shadow-md);
  background-color: var(--color-background-mute);
  border-color: var(--button-primary);
}

.project-link:hover::before {
  transform: translateX(100%);
}

.github-icon {
  font-size: 18px;
  opacity: 0.8;
  transition: all 0.3s ease;
}

.project-link:hover .github-icon {
  opacity: 1;
  transform: scale(1.2) rotate(10deg);
}

.project-text {
  font-weight: 500;
  position: relative;
}

.project-text::after {
  content: '';
  position: absolute;
  bottom: -2px;
  left: 0;
  width: 0;
  height: 1px;
  background: var(--gradient-primary);
  transition: width 0.3s ease;
}

.project-link:hover .project-text::after {
  width: 100%;
}

/* 移动端优化 */
@media (max-width: 768px) {
  .project-link {
    font-size: 12px;
    padding: 8px 14px;
  }
  
  .github-icon {
    font-size: 16px;
  }
}

/* 小屏幕手机进一步优化 */
@media (max-width: 480px) {
  .project-link {
    font-size: 11px;
    padding: 6px 12px;
  }
  
  .github-icon {
    font-size: 14px;
  }
}
</style> 