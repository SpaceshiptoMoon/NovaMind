<template>
  <div class="login-view">
    <el-form
      ref="formRef"
      :model="form"
      :rules="rules"
      label-position="top"
      class="login-form"
      @submit.prevent="handleLogin"
    >
      <el-form-item label="用户名" prop="username">
        <el-input
          v-model="form.username"
          placeholder="请输入用户名"
          size="large"
          :prefix-icon="User"
        />
      </el-form-item>

      <el-form-item label="密码" prop="password">
        <el-input
          v-model="form.password"
          type="password"
          placeholder="请输入密码"
          size="large"
          :prefix-icon="Lock"
          show-password
          @keyup.enter="handleLogin"
        />
      </el-form-item>

      <div class="form-options">
        <el-checkbox v-model="rememberMe">记住我</el-checkbox>
        <el-button link size="small" @click="handleForgotPassword">忘记密码？</el-button>
      </div>

      <el-button
        type="primary"
        size="large"
        :loading="loading"
        class="login-btn"
        @click="handleLogin"
      >
        登录
      </el-button>
    </el-form>

    <div class="register-link">
      没有账号？<el-button link size="small" @click="goRegister">去注册</el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 登录页（/login）
 *
 * 对应路由 Login，用户名密码登录；登录后按强制改密标记或 redirect 参数跳转。
 */

import { ref, reactive } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { User, Lock } from '@element-plus/icons-vue'
import { useUserStore } from '@/stores/user'
import { extractApiMessage } from '@/api'
import { isSafeInternalPath } from '@/utils/internalPath'

const router = useRouter()
const route = useRoute()
const userStore = useUserStore()

const formRef = ref()
const loading = ref(false)
const rememberMe = ref(false)

const form = reactive({
  username: '',
  password: '',
})

const rules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

/** 校验表单并登录，按 must_change_password 或 redirect 查询参数决定落地页 */
const handleLogin = async () => {
  if (!formRef.value) return

  await formRef.value.validate(async (valid: boolean) => {
    if (!valid) return

    loading.value = true
    try {
      // store.login 仅在令牌持久化（响应式镜像 + localStorage）与资料/权限
      // 初始化完成后 resolve——此处跳转必然晚于持久化，守卫读 token 不会落空；
      // 强制改密用户的资料拉取 403 已由 store 按非致命处理（D-11 登录弹回竞态）
      const data = await userStore.login(form.username, form.password)
      ElMessage.success('登录成功')
      if (data.must_change_password) {
        router.push('/home/change-password?forced=1')
      } else {
        // 登录成功直跳控制台（走查建议：已认证用户不再停留营销落地页）；
        // redirect 来自 URL 查询参数（不可信），仅放行站内相对路径，`//host` 等外跳形态回落默认页
        const redirect = route.query.redirect
        router.push(isSafeInternalPath(redirect) ? redirect : '/home/spaces')
      }
    } catch (error: unknown) {
      // 后端业务消息在信封 error.message（节流/凭证错误等），经全站唯一的
      // 错误形状知识 extractApiMessage 提取（对齐拦截器取值口径）；
      // 无信封消息时回落通用文案。登录端点的 401 不走拦截器统一 toast，
      // 此处即登录失败的单一提示点
      ElMessage.error(extractApiMessage(error) || '登录失败')
    } finally {
      loading.value = false
    }
  })
}

function handleForgotPassword() {
  router.push('/forgot-password')
}

function goRegister() {
  router.push('/register')
}
</script>

<style scoped>
.login-form {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
}

.form-options {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--space-5);
}

.forgot-link {
  font-size: var(--text-sm);
  color: var(--color-primary);
  text-decoration: none;
  cursor: pointer;
}

.forgot-link:hover {
  color: var(--color-primary-hover);
}

.login-btn {
  width: 100%;
  height: 44px;
  font-weight: var(--weight-medium);
}

.register-link {
  text-align: center;
  margin-top: var(--space-5);
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
}

.register-link a {
  color: var(--color-primary);
  text-decoration: none;
  margin-left: var(--space-1);
  font-weight: var(--weight-medium);
  cursor: pointer;
}

.register-link a:hover {
  color: var(--color-primary-hover);
}
</style>
