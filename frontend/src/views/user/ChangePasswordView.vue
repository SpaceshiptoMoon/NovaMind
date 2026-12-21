<template>
  <div class="change-password-view">
    <div class="page-header">
      <div>
        <p class="eyebrow">Security</p>
        <h2>修改密码</h2>
        <p class="desc">修改成功后将自动登出，请使用新密码重新登录</p>
      </div>
    </div>

    <div class="change-password-content">
      <div class="section-card">
        <el-alert
          v-if="isForced"
          title="管理员已重置您的密码，请修改密码后继续使用"
          type="warning"
          :closable="false"
          show-icon
          class="force-alert"
        />
        <el-form
          ref="formRef"
          :model="form"
          :rules="rules"
          label-position="top"
          @submit.prevent="handleSubmit"
        >
          <el-form-item label="当前密码" prop="oldPassword">
            <el-input
              v-model="form.oldPassword"
              type="password"
              placeholder="请输入当前密码"
              show-password
            />
          </el-form-item>
          <el-form-item label="新密码" prop="newPassword">
            <el-input
              v-model="form.newPassword"
              type="password"
              placeholder="8-30位，需包含大小写字母、数字和特殊字符"
              show-password
            />
          </el-form-item>
          <el-form-item label="确认新密码" prop="confirmPassword">
            <el-input
              v-model="form.confirmPassword"
              type="password"
              placeholder="再次输入新密码"
              show-password
            />
          </el-form-item>
          <el-button type="primary" :loading="loading" @click="handleSubmit"> 确认修改 </el-button>
        </el-form>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 用户自助修改密码页。
 *
 * 对应路由 /home/change-password，验证旧密码后提交新密码，成功即登出并跳转登录页；
 * 管理员重置密码后的强制修改场景（query.forced=1）在页顶展示警示条。
 */

import { ref, reactive, computed } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import type { FormInstance, FormRules } from 'element-plus'
import { userApi } from '@/api/user'
import { useUserStore } from '@/stores/user'
import { PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH, newPasswordRule } from '@/utils/passwordPolicy'

const router = useRouter()
const route = useRoute()
const userStore = useUserStore()
const formRef = ref<FormInstance>()
const loading = ref(false)

const isForced = computed(() => route.query.forced === '1')

const form = reactive({
  oldPassword: '',
  newPassword: '',
  confirmPassword: '',
})

const rules: FormRules = {
  oldPassword: [{ required: true, message: '请输入当前密码', trigger: 'blur' }],
  newPassword: [
    { required: true, message: '请输入新密码', trigger: 'blur' },
    {
      min: PASSWORD_MIN_LENGTH,
      max: PASSWORD_MAX_LENGTH,
      message: `密码长度为${PASSWORD_MIN_LENGTH}-${PASSWORD_MAX_LENGTH}位`,
      trigger: 'blur',
    },
    // 原先仅校验长度、依赖后端兜底报错——恢复完整强度校验（与后端权威规则对齐）
    newPasswordRule(),
    {
      validator: (_rule: unknown, value: string, callback: (err?: Error) => void) => {
        if (value && value === form.oldPassword) {
          callback(new Error('新密码不能与当前密码相同'))
        } else {
          callback()
        }
      },
      trigger: 'blur',
    },
  ],
  confirmPassword: [
    { required: true, message: '请确认新密码', trigger: 'blur' },
    {
      validator: (_rule: unknown, value: string, callback: (err?: Error) => void) => {
        if (value !== form.newPassword) {
          callback(new Error('两次输入的密码不一致'))
        } else {
          callback()
        }
      },
      trigger: 'blur',
    },
  ],
}

/** 校验表单后提交改密请求，成功即登出并跳转登录页。 */
async function handleSubmit() {
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return

  loading.value = true
  try {
    await userApi.changePassword(form.oldPassword, form.newPassword)
    ElMessage.success('密码修改成功')
    userStore.logout()
    router.push('/login')
  } catch {
    ElMessage.error('密码修改失败，请检查当前密码是否正确')
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
/* 根容器：与 UserManageView 等系统页统一 */
.change-password-view {
  width: 100%;
  padding: var(--space-5) var(--space-6);
}

/* ===== 页头卡片（对齐 ModelConfigView 三件套） ===== */
.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: var(--space-4);
  flex-wrap: wrap;
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-xl);
  padding: var(--space-5) var(--space-6);
  margin-bottom: var(--space-5);
}

.eyebrow {
  margin: 0 0 var(--space-1);
  font-size: 12px;
  font-weight: var(--weight-semibold);
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: var(--color-text-faint);
}

.page-header h2 {
  margin: 0 0 var(--space-1);
  font-size: 22px;
  font-weight: var(--weight-bold);
}

.page-header .desc {
  color: var(--color-text-muted);
  font-size: var(--text-base);
  margin: 0;
  max-width: 560px;
}

/* ===== 表单卡片 ===== */
.change-password-content {
  max-width: 560px;
}
.section-card {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-xl);
  padding: var(--space-5) var(--space-6);
}

.force-alert {
  margin-bottom: var(--space-4);
}

@media (max-width: 720px) {
  .page-header {
    padding: var(--space-4);
  }
}
</style>
